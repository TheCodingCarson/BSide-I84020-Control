import asyncio
from collections import deque
import ctypes
import io
import os
import sys
import time
import traceback
import webbrowser
import serial.tools.list_ports
from nicegui import app, ui
from pymodbus.client import ModbusSerialClient

# --- BSIDE I8 / eTOMMENS MODBUS REGISTER MAP ---
REG_OUTPUT_STATE = 0x0001 # R/W: 0 = OFF, 1 = ON
REG_V_OUT        = 0x0010 # R:   Actual Voltage (x100 -> 2 decimals)
REG_I_OUT        = 0x0011 # R:   Actual Current (x100 on I84020, x1000 on I8305/3010)
REG_OVP          = 0x0020 # R/W: Over-Voltage Protection (x100)
REG_OCP          = 0x0021 # R/W: Over-Current Protection (x100 on I84020, x1000 if 3 decimals)
REG_V_SET        = 0x0030 # R/W: Target Voltage (x100)
REG_I_SET        = 0x0031 # R/W: Target Current (x100 on I84020, x1000 if 3 decimals)

APP_PORT = 8080
GITHUB_URL = 'https://github.com/TheCodingCarson'

log_history: deque[str] = deque(maxlen=300)


class TeeStream(io.TextIOBase):
    def __init__(self, original):
        super().__init__()
        self._original = original

    def write(self, s):
        if not s:
            return 0
        log_history.append(s)
        if self._original is not None:
            try:
                self._original.write(s)
                self._original.flush()
            except Exception:
                pass
        return len(s)

    def flush(self):
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:
                pass

def resource_path(filename: str) -> str:
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, filename)

def install_log_capture():
    if not isinstance(sys.stdout, TeeStream):
        sys.stdout = TeeStream(sys.stdout)
    if not isinstance(sys.stderr, TeeStream):
        sys.stderr = TeeStream(sys.stderr)


install_log_capture()


def is_console_visible() -> bool:
    if os.name != 'nt':
        return False
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    if not hwnd:
        return False
    return bool(ctypes.windll.user32.IsWindowVisible(hwnd))


def set_console_visible(show: bool) -> bool:
    if os.name != 'nt':
        return False
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    hwnd = kernel32.GetConsoleWindow()

    if show:
        created = False
        if not hwnd:
            created = bool(kernel32.AllocConsole())
            hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            SW_SHOW = 5
            user32.ShowWindow(hwnd, SW_SHOW)
            try:
                conout = open('CONOUT$', 'w', encoding='utf-8', errors='replace')
                sys.stdout = TeeStream(conout)
                sys.stderr = TeeStream(conout)
                if created and log_history:
                    conout.write(''.join(log_history))
                    conout.flush()
            except Exception:
                pass
            return True
        return False
    else:
        if hwnd:
            SW_HIDE = 0
            user32.ShowWindow(hwnd, SW_HIDE)
        return False


state = {
    'port': 'COM3',
    'baud': 9600,
    'slave': 1,
    'i_scale': 100.0,     # Use 100.0 for I84020 (2 decimals); 1000.0 if 3 decimals
    'connected': False,
    'status_msg': 'Starting serial poller...',
    'output': False,
    'v_out': 0.00,
    'i_out': 0.00,
    'p_out': 0.00,
    'v_set': 5.00,
    'i_set': 2.00,
    'ovp': 5.00,
    'ocp': 2.00,
    'obs_enabled': False,
    'console_visible': False,
    'editing': set(),
    'write_queue': [],
    'hold_until': {},
    'last_enter_at': {},
    'polling': False,
    'running': True,
}

client = None
poll_task = None


def get_ports():
    ports = [p.device for p in serial.tools.list_ports.comports()]
    return ports if ports else ['COM3']


def close_serial():
    global client
    if client is not None:
        try:
            client.close()
        except Exception:
            pass
        client = None


def close_app():
    state['running'] = False
    try:
        app.native.main_window.destroy()
    except Exception:
        pass
    try:
        app.shutdown()
    except Exception:
        pass


def open_github():
    webbrowser.open(GITHUB_URL)


def reconnect():
    global client
    close_serial()
    try:
        client = ModbusSerialClient(port=state['port'], baudrate=int(state['baud']), timeout=0.4)
        opened = client.connect()
        state['status_msg'] = f"Opened {state['port']} @ {state['baud']}, polling..." if opened else f"Failed to open {state['port']}"
    except Exception as e:
        client = None
        state['connected'] = False
        state['status_msg'] = f"Port error ({state['port']}): {e}"


def queue_write(reg, value, scale=100.0, key=None, label=''):
    if value is None:
        return
    try:
        raw = int(round(float(value) * float(scale)))
    except (ValueError, TypeError):
        return
    if key:
        state['hold_until'][key] = time.monotonic() + 1.5
    state['write_queue'] = [item for item in state['write_queue'] if item[0] != reg]
    state['write_queue'].append((reg, raw, label))


def on_enter_write(reg, value, scale_getter, key, label):
    if key:
        state['last_enter_at'][key] = time.monotonic()
    queue_write(reg, value, scale=scale_getter(), key=key, label=label)


def on_blur_write(reg, value, scale_getter, key, label):
    state['editing'].discard(key)
    if key and (time.monotonic() - state['last_enter_at'].get(key, 0.0)) < 0.25:
        return
    queue_write(reg, value, scale=scale_getter(), key=key, label=label)


def send_modbus_write(sid, reg, raw):
    try:
        res16 = client.write_registers(reg, [raw], device_id=sid)
        if not res16.isError():
            return True, 'FC16'
    except TypeError:
        try:
            res16 = client.write_registers(reg, [raw], slave=sid)
            if not res16.isError():
                return True, 'FC16'
        except Exception:
            pass
    except Exception:
        pass

    try:
        res06 = client.write_register(reg, raw, device_id=sid)
        if not res06.isError():
            return True, 'FC06'
        return False, str(res06)
    except TypeError:
        try:
            res06 = client.write_register(reg, raw, slave=sid)
            if not res06.isError():
                return True, 'FC06'
            return False, str(res06)
        except Exception as e:
            return False, str(e)
    except Exception as e:
        return False, str(e)


def read_regs(sid, addr, count):
    try:
        return client.read_holding_registers(addr, count=count, device_id=sid)
    except TypeError:
        return client.read_holding_registers(addr, count=count, slave=sid)


def poll_psu():
    global client
    if state['polling']:
        return
    state['polling'] = True
    try:
        if client is None or not client.connected:
            reconnect()
            if client is None or not client.connected:
                state['connected'] = False
                return

        sid = int(state['slave'])
        iscale = float(state['i_scale'])
        now = time.monotonic()

        # 1. Flush queued writes first so serial access stays strictly single-threaded
        last_write_info = None
        while state['write_queue']:
            reg, raw, label = state['write_queue'].pop(0)
            ok, detail = send_modbus_write(sid, reg, raw)
            if ok:
                last_write_info = f"OK ({detail}) {label} [0x{reg:04X}={raw}]"
            else:
                last_write_info = f"WRITE FAILED {label} [0x{reg:04X}]: {detail}"
                print(last_write_info)

        # 2. Read Output State
        res_sw = read_regs(sid, REG_OUTPUT_STATE, 1)
        if res_sw.isError():
            state['connected'] = False
            state['status_msg'] = f"No reply on {state['port']} (ID {sid}, {state['baud']} baud)"
            return

        state['connected'] = True
        if now > state['hold_until'].get('output', 0.0):
            state['output'] = bool(res_sw.registers[0])

        # 3. Read Live Voltage & Current
        res_out = read_regs(sid, REG_V_OUT, 2)
        if not res_out.isError():
            state['v_out'] = res_out.registers[0] / 100.0
            state['i_out'] = res_out.registers[1] / iscale
            state['p_out'] = state['v_out'] * state['i_out']

        # 4. Read Set V & I
        res_set = read_regs(sid, REG_V_SET, 2)
        if not res_set.isError():
            if now > state['hold_until'].get('v_set', 0.0):
                state['v_set'] = res_set.registers[0] / 100.0
            if now > state['hold_until'].get('i_set', 0.0):
                state['i_set'] = res_set.registers[1] / iscale

        # 5. Read OVP & OCP
        res_prot = read_regs(sid, REG_OVP, 2)
        if not res_prot.isError():
            if now > state['hold_until'].get('ovp', 0.0):
                state['ovp'] = res_prot.registers[0] / 100.0
            if now > state['hold_until'].get('ocp', 0.0):
                state['ocp'] = res_prot.registers[1] / iscale

        if last_write_info:
            state['status_msg'] = last_write_info
        else:
            state['status_msg'] = f"Connected | {state['port']} @ {state['baud']} (ID {sid})"
    except Exception as e:
        state['connected'] = False
        state['status_msg'] = f"Poll error: {e}"
        traceback.print_exc()
    finally:
        state['polling'] = False


async def poll_loop():
    reconnect()
    while state['running']:
        await asyncio.to_thread(poll_psu)
        await asyncio.sleep(0.45)


def toggle_output():
    new_val = 0 if state['output'] else 1
    state['output'] = bool(new_val)
    queue_write(REG_OUTPUT_STATE, new_val, scale=1.0, key='output', label='OUTPUT')


def set_live_badge(badge_el, key: str, now: float):
    is_live = (
        state['connected']
        and key not in state['editing']
        and now > state['hold_until'].get(key, 0.0)
    )
    if is_live:
        badge_el.set_text('✓ LIVE')
        badge_el.classes(replace='text-[9px] font-mono font-bold tracking-wider text-emerald-400')
    else:
        badge_el.set_text('···')
        badge_el.classes(replace='text-[9px] font-mono font-bold tracking-wider text-slate-600')


def build_live_readout():
    """Shared live V/I/W + status readout used by both the main panel and OBS overlay."""
    with ui.row().classes('items-baseline gap-1'):
        v_label = ui.label('0.00').classes('font-mono tabular-nums text-6xl font-bold text-white tracking-tight leading-none')
        ui.label('V').classes('font-mono text-2xl font-bold text-slate-400')

    with ui.row().classes('items-baseline gap-1 mt-1.5'):
        i_label = ui.label('0.00').classes('font-mono tabular-nums text-6xl font-bold text-yellow-400 tracking-tight leading-none')
        ui.label('A').classes('font-mono text-2xl font-bold text-yellow-600')

    with ui.row().classes('items-center gap-2 mt-2.5'):
        p_label = ui.label('0.00 W').classes('font-mono tabular-nums text-xs font-semibold text-cyan-400 bg-cyan-950/50 border border-cyan-800/40 px-3 py-0.5 rounded-full')
        mode_badge = ui.label('STANDBY').classes('font-mono text-[10px] font-bold tracking-wider text-slate-400 bg-slate-900 border border-slate-800 px-2.5 py-0.5 rounded-full')

    return v_label, i_label, p_label, mode_badge


def sync_live_readout(v_label, i_label, p_label, mode_badge):
    v_label.set_text(f"{state['v_out']:.2f}")
    i_label.set_text(f"{state['i_out']:.2f}")
    p_label.set_text(f"{state['p_out']:.2f} W")

    if state['output']:
        mode_badge.set_text('LIVE OUTPUT')
        mode_badge.classes(replace='font-mono text-[10px] font-bold tracking-wider text-emerald-400 bg-emerald-950/60 border border-emerald-800/60 px-2.5 py-0.5 rounded-full')
    else:
        mode_badge.set_text('STANDBY')
        mode_badge.classes(replace='font-mono text-[10px] font-bold tracking-wider text-slate-400 bg-slate-900 border border-slate-800 px-2.5 py-0.5 rounded-full')


available_ports = get_ports()
if available_ports:
    state['port'] = available_ports[0]


# --- MAIN CONTROL PANEL PAGE ---
@ui.page('/')
def main_page():
    ui.dark_mode().enable()
    ui.add_head_html(
        '<style>'
        'html, body, #q-app, .q-page, .nicegui-content {'
        '  overflow: hidden !important;'
        '  margin: 0 !important;'
        '  padding: 0 !important;'
        '  width: 100% !important;'
        '  height: 100% !important;'
        '  background: #0e131f !important;'
        '}'
        '.pywebview-drag-region { -webkit-app-region: drag; app-region: drag; }'
        '.no-drag { -webkit-app-region: no-drag; app-region: no-drag; }'
        '</style>'
    )
    ui.query('body').classes('bg-[#0e131f] overflow-hidden select-none')

    base_obs_url = f"http://localhost:{APP_PORT}/obs"
    transparent_obs_url = f"http://localhost:{APP_PORT}/obs?bg=transparent"

    with ui.dialog() as obs_help_dialog, ui.card().classes('bg-[#111622] border border-slate-700/80 text-slate-200 max-w-md w-full rounded-2xl p-4 gap-2.5'):
        with ui.row().classes('w-full items-center justify-between'):
            ui.label('OBS Browser Source Guide').classes('text-sm font-bold tracking-wide text-white')
            ui.button(icon='close', on_click=obs_help_dialog.close).props('flat dense round size=xs').classes('text-slate-400')

        ui.label('Suggested OBS Browser source dimensions: 380 × 270').classes('text-xs font-mono font-semibold text-indigo-300 bg-indigo-950/60 border border-indigo-800/50 rounded-lg px-3 py-2')

        with ui.column().classes('gap-1'):
            ui.label('Standard (Solid Black)').classes('text-[11px] font-bold text-slate-400')
            ui.label(base_obs_url).classes('text-xs font-mono text-slate-300 bg-[#0b0e14] border border-slate-800 rounded-lg px-3 py-2 select-all')

        with ui.column().classes('gap-1'):
            ui.label('Transparent Overlay').classes('text-[11px] font-bold text-slate-400')
            ui.label(transparent_obs_url).classes('text-xs font-mono text-slate-300 bg-[#0b0e14] border border-slate-800 rounded-lg px-3 py-2 select-all')

    def toggle_obs():
        state['obs_enabled'] = not state['obs_enabled']
        if state['obs_enabled']:
            ui.notify(f"OBS Overlay ON: {base_obs_url}", type='positive', position='top')
        else:
            ui.notify("OBS Overlay turned OFF", type='info', position='top')

    def toggle_console():
        next_vis = not state['console_visible']
        set_console_visible(next_vis)
        state['console_visible'] = is_console_visible() if next_vis else False

    with ui.column().classes('w-full h-full bg-[#0e131f] p-0 gap-0 overflow-hidden'):

        # Top Header Bar (draggable for frameless window)
        with ui.row().classes('pywebview-drag-region w-full items-center justify-between px-4 py-2 bg-[#161d2d] border-b border-slate-800/80'):
            with ui.row().classes('items-center gap-2'):
                status_dot = ui.icon('circle', size='10px').classes('text-rose-500')
                ui.label('BSIDE I84020').classes('text-xs font-bold tracking-widest text-slate-300')

            with ui.row().classes('no-drag items-center gap-1.5'):
                console_btn = ui.button(icon='terminal', on_click=toggle_console).props('flat dense round size=sm').classes(
                    'text-slate-400 hover:text-indigo-300 transition-colors'
                ).tooltip('Show / hide console')
                obs_btn = ui.button('OBS OFF', on_click=toggle_obs).props('unelevated rounded').classes(
                    'text-[11px] font-bold px-2.5 py-0.5 bg-slate-800/90 text-slate-400 border border-slate-700/70 transition-all'
                )
                out_btn = ui.button('OUTPUT OFF', on_click=toggle_output).props('unelevated rounded').classes(
                    'text-xs font-bold px-3 py-0.5 bg-slate-800 text-slate-400 transition-all'
                )
                ui.button(icon='close', on_click=close_app).props('flat dense round size=sm').classes(
                    'text-slate-400 hover:text-rose-400 hover:bg-rose-950/50 transition-colors'
                ).tooltip('Close app')

        # OBS URL Bar (shown when OBS Overlay is enabled)
        obs_bar = ui.row().classes('w-full items-center justify-between px-4 py-1 bg-indigo-950/60 border-b border-indigo-800/50')
        obs_bar.set_visibility(state['obs_enabled'])
        with obs_bar:
            with ui.row().classes('items-center gap-1.5'):
                ui.icon('videocam', size='14px').classes('text-indigo-400')
                ui.label(base_obs_url).classes('text-[11px] font-mono text-indigo-200 select-all')
            with ui.row().classes('items-center gap-1'):
                ui.button(
                    icon='help_outline',
                    on_click=obs_help_dialog.open,
                ).props('flat dense size=xs').classes('text-indigo-300').tooltip('OBS URL & size help')
                ui.button(
                    icon='content_copy',
                    on_click=lambda: (
                        ui.run_javascript(f'navigator.clipboard.writeText("{base_obs_url}")'),
                        ui.notify('Copied OBS URL to clipboard', type='positive'),
                    ),
                ).props('flat dense size=xs').classes('text-indigo-300')
                ui.button(
                    icon='open_in_new',
                    on_click=lambda: ui.navigate.to('/obs', new_tab=True),
                ).props('flat dense size=xs').classes('text-indigo-300')

        # Connection Toolbar
        with ui.row().classes('w-full items-center justify-between px-4 py-1 bg-[#0e131f] border-b border-slate-800/60 gap-2'):
            ui.select(available_ports, value=state['port'],
                      on_change=lambda e: (state.update({'port': e.value}), reconnect())).props('dense borderless').classes('text-xs font-mono text-slate-300 w-24')
            ui.select([9600, 19200, 38400, 57600, 115200], value=9600,
                      on_change=lambda e: (state.update({'baud': e.value}), reconnect())).props('dense borderless').classes('text-xs font-mono text-slate-300 w-24')
            ui.number(value=1, min=1, max=247, step=1, prefix='ID:',
                      on_change=lambda e: state.update({'slave': int(e.value or 1)})).props('dense borderless').classes('text-xs font-mono text-slate-300 w-16')

        # OLED Display Area
        with ui.column().classes('w-full bg-black py-5 px-5 items-center justify-center gap-0.5'):
            v_label, i_label, p_label, mode_badge = build_live_readout()

        # Bottom Settings Panel
        with ui.column().classes('w-full bg-[#151b28] p-3.5 gap-2.5 border-t border-slate-800'):
            with ui.grid(columns=2).classes('w-full gap-2.5'):
                # Set Voltage
                with ui.column().classes('bg-[#0d111a] border border-slate-800/90 rounded-xl px-3 py-2 gap-0.5'):
                    with ui.row().classes('w-full items-center justify-between'):
                        ui.label('SET VOLTAGE').classes('text-[10px] font-bold tracking-wider text-slate-500')
                        v_live_badge = ui.label('···').classes('text-[9px] font-mono font-bold tracking-wider text-slate-600')
                    v_set_in = ui.number(value=5.00, format='%.2f', min=0, max=40, step=0.1).props('dense borderless suffix="V"').classes('font-mono tabular-nums text-lg font-bold text-white')
                    v_set_in.on('focus', lambda: state['editing'].add('v_set'))
                    v_set_in.on('blur', lambda: on_blur_write(REG_V_SET, v_set_in.value, lambda: 100.0, 'v_set', 'V-SET'))
                    v_set_in.on('keydown.enter', lambda: on_enter_write(REG_V_SET, v_set_in.value, lambda: 100.0, 'v_set', 'V-SET'))

                # Set Current
                with ui.column().classes('bg-[#0d111a] border border-slate-800/90 rounded-xl px-3 py-2 gap-0.5'):
                    with ui.row().classes('w-full items-center justify-between'):
                        ui.label('SET CURRENT').classes('text-[10px] font-bold tracking-wider text-slate-500')
                        i_live_badge = ui.label('···').classes('text-[9px] font-mono font-bold tracking-wider text-slate-600')
                    i_set_in = ui.number(value=2.00, format='%.2f', min=0, max=20, step=0.1).props('dense borderless suffix="A"').classes('font-mono tabular-nums text-lg font-bold text-yellow-400')
                    i_set_in.on('focus', lambda: state['editing'].add('i_set'))
                    i_set_in.on('blur', lambda: on_blur_write(REG_I_SET, i_set_in.value, lambda: float(state['i_scale']), 'i_set', 'I-SET'))
                    i_set_in.on('keydown.enter', lambda: on_enter_write(REG_I_SET, i_set_in.value, lambda: float(state['i_scale']), 'i_set', 'I-SET'))

                # OVP
                with ui.column().classes('bg-[#0d111a] border border-slate-800/90 rounded-xl px-3 py-2 gap-0.5'):
                    with ui.row().classes('w-full items-center justify-between'):
                        ui.label('OVP LIMIT').classes('text-[10px] font-bold tracking-wider text-slate-500')
                        ovp_live_badge = ui.label('···').classes('text-[9px] font-mono font-bold tracking-wider text-slate-600')
                    ovp_in = ui.number(value=5.00, format='%.2f', min=0, max=42, step=0.1).props('dense borderless suffix="V"').classes('font-mono tabular-nums text-base font-semibold text-rose-400')
                    ovp_in.on('focus', lambda: state['editing'].add('ovp'))
                    ovp_in.on('blur', lambda: on_blur_write(REG_OVP, ovp_in.value, lambda: 100.0, 'ovp', 'OVP'))
                    ovp_in.on('keydown.enter', lambda: on_enter_write(REG_OVP, ovp_in.value, lambda: 100.0, 'ovp', 'OVP'))

                # OCP
                with ui.column().classes('bg-[#0d111a] border border-slate-800/90 rounded-xl px-3 py-2 gap-0.5'):
                    with ui.row().classes('w-full items-center justify-between'):
                        ui.label('OCP LIMIT').classes('text-[10px] font-bold tracking-wider text-slate-500')
                        ocp_live_badge = ui.label('···').classes('text-[9px] font-mono font-bold tracking-wider text-slate-600')
                    ocp_in = ui.number(value=2.00, format='%.2f', min=0, max=21, step=0.1).props('dense borderless suffix="A"').classes('font-mono tabular-nums text-base font-semibold text-amber-400')
                    ocp_in.on('focus', lambda: state['editing'].add('ocp'))
                    ocp_in.on('blur', lambda: on_blur_write(REG_OCP, ocp_in.value, lambda: float(state['i_scale']), 'ocp', 'OCP'))
                    ocp_in.on('keydown.enter', lambda: on_enter_write(REG_OCP, ocp_in.value, lambda: float(state['i_scale']), 'ocp', 'OCP'))

        # Diagnostic Footer + Attribution (flex-1 so any extra vertical space matches #0e131f seamlessly)
        with ui.column().classes('flex-1 w-full bg-[#0e131f] border-t border-slate-800/80 py-1.5 px-4 gap-0.5 items-center justify-start'):
            status_label = ui.label('Initializing...').classes('w-full text-center text-[11px] font-mono text-slate-400')
            ui.label('Made by CodingCarson').on('click', open_github).classes(
                'text-[10px] font-mono text-slate-500 hover:text-indigo-400 underline-offset-2 hover:underline cursor-pointer transition-colors'
            ).tooltip(GITHUB_URL)

    def update_main_ui():
        now = time.monotonic()
        sync_live_readout(v_label, i_label, p_label, mode_badge)
        status_label.set_text(state['status_msg'])

        set_live_badge(v_live_badge, 'v_set', now)
        set_live_badge(i_live_badge, 'i_set', now)
        set_live_badge(ovp_live_badge, 'ovp', now)
        set_live_badge(ocp_live_badge, 'ocp', now)

        if state['connected']:
            if 'v_set' not in state['editing'] and now > state['hold_until'].get('v_set', 0.0):
                v_set_in.set_value(state['v_set'])
            if 'i_set' not in state['editing'] and now > state['hold_until'].get('i_set', 0.0):
                i_set_in.set_value(state['i_set'])
            if 'ovp' not in state['editing'] and now > state['hold_until'].get('ovp', 0.0):
                ovp_in.set_value(state['ovp'])
            if 'ocp' not in state['editing'] and now > state['hold_until'].get('ocp', 0.0):
                ocp_in.set_value(state['ocp'])

        status_dot.classes(replace='text-emerald-400' if state['connected'] else 'text-rose-500')

        if state['console_visible']:
            console_btn.classes(replace='text-indigo-400 bg-indigo-950/60 transition-colors')
        else:
            console_btn.classes(replace='text-slate-400 hover:text-indigo-300 transition-colors')

        if state['obs_enabled']:
            obs_btn.set_text('OBS LIVE')
            obs_btn.classes(replace='text-[11px] font-bold px-2.5 py-0.5 bg-indigo-500 text-white shadow-lg shadow-indigo-500/20 transition-all')
            obs_bar.set_visibility(True)
        else:
            obs_btn.set_text('OBS OFF')
            obs_btn.classes(replace='text-[11px] font-bold px-2.5 py-0.5 bg-slate-800/90 text-slate-400 border border-slate-700/70 transition-all')
            obs_bar.set_visibility(False)

        if state['output']:
            out_btn.set_text('OUTPUT ON')
            out_btn.classes(replace='text-xs font-bold px-3 py-0.5 bg-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/20')
        else:
            out_btn.set_text('OUTPUT OFF')
            out_btn.classes(replace='text-xs font-bold px-3 py-0.5 bg-slate-800 text-slate-400')

    ui.timer(0.25, update_main_ui)


# --- OBS BROWSER SOURCE PAGE (LIVE DISPLAY ONLY) ---
@ui.page('/obs')
def obs_page(bg: str = 'black'):
    ui.dark_mode().enable()
    transparent = bg.lower() in ('transparent', 'clear', 'none', '0')

    if transparent:
        ui.add_head_html('<style>html, body, .q-page, .nicegui-content { background: transparent !important; }</style>')
        body_cls = 'bg-transparent overflow-hidden'
        card_cls = 'bg-black/85 border border-slate-800/80 rounded-3xl py-7 px-8 items-center justify-center gap-1'
    else:
        body_cls = 'bg-black overflow-hidden'
        card_cls = 'bg-black py-8 px-6 items-center justify-center gap-1'

    ui.query('body').classes(body_cls)

    with ui.column().classes('w-full min-h-screen items-center justify-center p-2'):
        active_box = ui.column().classes(card_cls)
        with active_box:
            v_label, i_label, p_label, mode_badge = build_live_readout()

        disabled_box = ui.column().classes('items-center justify-center gap-1 px-6 py-4 rounded-2xl bg-slate-950/90 border border-slate-800')
        with disabled_box:
            ui.label('OBS OVERLAY OFF').classes('font-mono text-xs font-bold tracking-widest text-slate-400')
            ui.label('Enable OBS LIVE in the main control panel').classes('font-mono text-[10px] text-slate-600')

    def update_obs_ui():
        enabled = state['obs_enabled']
        active_box.set_visibility(enabled)
        disabled_box.set_visibility(not enabled)
        if enabled:
            sync_live_readout(v_label, i_label, p_label, mode_badge)

    update_obs_ui()
    ui.timer(0.25, update_obs_ui)


@app.on_startup
async def on_startup():
    global poll_task
    state['running'] = True
    poll_task = asyncio.create_task(poll_loop())


@app.on_shutdown
async def on_shutdown():
    global poll_task
    state['running'] = False
    if poll_task is not None:
        poll_task.cancel()
        try:
            await poll_task
        except asyncio.CancelledError:
            pass
        poll_task = None
    close_serial()


ui.run(
    title='BSIDE I84020 Control',
    port=APP_PORT,
    reload=False,
    native=True,
    frameless=True,
    favicon=resource_path('BSide I84020 Icon.ico'),
    window_size=(416, 610),
)