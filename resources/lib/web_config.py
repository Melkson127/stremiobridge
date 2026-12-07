# -*- coding: utf-8 -*-
"""Temporary LAN web portal + QR Code dialog to manage Stremio Bridge settings from a phone."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import os
import secrets
import socket
import threading
from urllib.parse import parse_qs, quote, urlparse

CLOSE_BTN_ID = 100
ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92

EDITABLE_SETTINGS = (
    "addon_url_1",
    "addon_url_2",
    "addon_url_3",
    "addon_url_4",
    "addon_url_5",
    "addon_url_6",
    "auto_setup_nimbus",
    "trailer_delay_secs",
    "auto_play_first",
    "preferred_addon",
    "preferred_quality",
    "preferred_language",
    "auto_next_episode",
    "playback_error_recovery",
    "skip_intro_mode",
    "skip_recap_enabled",
    "skip_credits_next_ep",
    "skip_intro_safety_ms",
    "request_timeout",
)

BOOL_SETTINGS = {
    "auto_setup_nimbus",
    "auto_play_first",
    "auto_next_episode",
    "playback_error_recovery",
    "skip_recap_enabled",
    "skip_credits_next_ep",
}

INT_SETTINGS = {
    "trailer_delay_secs": (1, 10, 1),
    "skip_intro_safety_ms": (0, 2000, 500),
    "request_timeout": (3, 30, 10),
}


def get_local_ip():
    """Return the host's primary LAN IPv4 address."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        try:
            sock.close()
        except Exception:
            pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def build_qr_url(target_url):
    return f"https://api.qrserver.com/v1/create-qr-code/?size=360x360&margin=10&data={quote(target_url, safe='')}"


def _esc(val):
    return html.escape(str(val or ""), quote=True)


def _select_options(name, current, choices):
    parts = [f'<select name="{_esc(name)}" id="{_esc(name)}">']
    for val, label in choices:
        sel = " selected" if str(current) == str(val) else ""
        parts.append(f'<option value="{_esc(val)}"{sel}>{_esc(label)}</option>')
    parts.append("</select>")
    return "".join(parts)


def _checkbox(name, current):
    checked = " checked" if str(current).lower() == "true" else ""
    return f'<input type="checkbox" name="{_esc(name)}" id="{_esc(name)}"{checked}>'


def render_config_html(token, state):
    """Render mobile-friendly HTML page with current addon settings."""
    connected = state.get("connected_account") or ""
    has_auth = bool(state.get("auth_key"))
    synced_count = len(state.get("synced_addons") or [])
    status_badge = (
        f'<span class="badge ok">Conectada: {_esc(connected or "Sessão ativa")} • {synced_count} addon(s)</span>'
        if has_auth
        else '<span class="badge warn">Desconectada</span>'
    )

    addon_inputs = []
    for i in range(1, 7):
        key = f"addon_url_{i}"
        addon_inputs.append(
            f'<label for="{key}">Addon #{i} (manifest.json)</label>'
            f'<input type="url" id="{key}" name="{key}" placeholder="https://.../manifest.json" value="{_esc(state.get(key, ""))}">'
        )

    synced_list_html = ""
    if state.get("synced_addons"):
        items = "".join(f"<li>{_esc(u)}</li>" for u in state["synced_addons"])
        synced_list_html = f'<details class="synced"><summary>Ver {synced_count} addon(s) sincronizado(s)</summary><ul>{items}</ul></details>'

    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stremio Bridge — Configurações</title>
<style>
  :root {{ color-scheme: dark; --bg:#0b0f17; --card:#141b29; --border:#253147; --accent:#4fc3f7; --ok:#81c784; --warn:#ffb74d; --err:#e57373; --text:#eef2f7; --muted:#90a4ae; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); padding:16px; }}
  .wrap {{ max-width:680px; margin:0 auto 48px; }}
  h1 {{ font-size:1.35rem; margin:0 0 4px; }}
  .sub {{ color:var(--muted); font-size:0.9rem; margin:0 0 16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:16px; margin-bottom:14px; }}
  .card h2 {{ font-size:1.05rem; margin:0 0 12px; color:var(--accent); }}
  label {{ display:block; font-size:0.86rem; color:var(--muted); margin:10px 0 4px; }}
  input[type=text], input[type=url], input[type=number], select {{ width:100%; padding:10px 12px; border-radius:10px; border:1px solid var(--border); background:#0d131f; color:var(--text); font-size:0.95rem; }}
  .row {{ display:flex; align-items:center; justify-content:space-between; gap:12px; padding:8px 0; border-bottom:1px solid #1c2536; }}
  .row:last-child {{ border-bottom:none; }}
  .row label {{ margin:0; color:var(--text); font-size:0.93rem; flex:1; }}
  input[type=checkbox] {{ width:22px; height:22px; accent-color:var(--accent); }}
  .btn {{ display:inline-block; width:100%; padding:12px 16px; border:none; border-radius:10px; font-size:0.96rem; font-weight:600; cursor:pointer; margin-top:8px; text-align:center; text-decoration:none; }}
  .btn-primary {{ background:var(--accent); color:#061018; }}
  .btn-secondary {{ background:#1f2a3d; color:var(--text); border:1px solid var(--border); }}
  .btn-danger {{ background:#3a1d22; color:#ffcdd2; border:1px solid #6b2b34; }}
  .btn-row {{ display:grid; grid-template-columns:1fr 1fr; gap:8px; }}
  .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:0.82rem; margin-bottom:10px; }}
  .badge.ok {{ background:#1b3826; color:var(--ok); }}
  .badge.warn {{ background:#3a2b16; color:var(--warn); }}
  .toast {{ position:fixed; bottom:16px; left:50%; transform:translateX(-50%); background:#1b3826; color:#c8e6c9; border:1px solid var(--ok); padding:10px 18px; border-radius:999px; font-size:0.9rem; display:none; z-index:99; max-width:90%; text-align:center; }}
  .toast.err {{ background:#3a1d22; color:#ffcdd2; border-color:var(--err); }}
  .synced summary {{ cursor:pointer; color:var(--muted); font-size:0.85rem; margin-top:10px; }}
  .synced ul {{ margin:8px 0 0; padding-left:18px; font-size:0.8rem; color:var(--muted); word-break:break-all; }}
  .link-box {{ margin-top:10px; padding:10px; border-radius:10px; background:#0d131f; border:1px dashed var(--accent); display:none; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Stremio Bridge</h1>
  <p class="sub">Gerencie conta, addons e reprodução direto pelo celular.</p>

  <div class="card">
    <h2>Conta Stremio</h2>
    <div id="acct-status">{status_badge}</div>
    <button type="button" class="btn btn-primary" onclick="startLink()">Conectar com Facebook / Google / E-mail</button>
    <div id="link-box" class="link-box"></div>
    <div class="btn-row">
      <button type="button" class="btn btn-secondary" onclick="syncNow()">Sincronizar addons</button>
      <button type="button" class="btn btn-danger" onclick="disconnectAcct()">Desconectar</button>
    </div>
    <label for="manual_auth_key">Ou cole sua AuthKey manualmente (web.stremio.com)</label>
    <input type="text" id="manual_auth_key" placeholder="Cole a authKey aqui" value="{_esc(state.get("auth_key", ""))}">
    <button type="button" class="btn btn-secondary" onclick="saveAuthKey()">Aplicar AuthKey</button>
    {synced_list_html}
  </div>

  <form id="cfg-form" onsubmit="return saveAll(event)">
    <div class="card">
      <h2>Addons Manuais (manifest.json)</h2>
      {''.join(addon_inputs)}
    </div>

    <div class="card">
      <h2>Reprodução & Seleção Automática</h2>
      <div class="row"><label for="auto_play_first">Ativar seleção automática de fonte</label>{_checkbox("auto_play_first", state.get("auto_play_first", "false"))}</div>
      <label for="preferred_addon">Addon preferido (vazio = qualquer)</label>
      <input type="text" id="preferred_addon" name="preferred_addon" value="{_esc(state.get("preferred_addon", ""))}">
      <label for="preferred_quality">Qualidade preferida</label>
      {_select_options("preferred_quality", state.get("preferred_quality", "any"), [("any", "Qualquer"), ("4k", "4K (2160p)"), ("1080p", "1080p (Full HD)"), ("720p", "720p (HD)"), ("sd", "SD (480p)")])}
      <label for="preferred_language">Idioma / Áudio preferido</label>
      {_select_options("preferred_language", state.get("preferred_language", "any"), [("any", "Qualquer"), ("dublado", "Dublado (PT-BR)"), ("dual", "Dual Áudio"), ("legendado", "Legendado"), ("original", "Original / Inglês")])}
      <div class="row"><label for="auto_next_episode">Próximo episódio automático</label>{_checkbox("auto_next_episode", state.get("auto_next_episode", "true"))}</div>
      <div class="row"><label for="playback_error_recovery">Abrir lista se o player falhar</label>{_checkbox("playback_error_recovery", state.get("playback_error_recovery", "true"))}</div>
    </div>

    <div class="card">
      <h2>Pular Abertura & Créditos</h2>
      <label for="skip_intro_mode">Modo de pulo de abertura</label>
      {_select_options("skip_intro_mode", state.get("skip_intro_mode", "button"), [("button", "Botão na tela (Recomendado)"), ("auto", "Pular automaticamente"), ("off", "Desativado")])}
      <div class="row"><label for="skip_recap_enabled">Detectar e pular resumo</label>{_checkbox("skip_recap_enabled", state.get("skip_recap_enabled", "true"))}</div>
      <div class="row"><label for="skip_credits_next_ep">Botão Próximo Episódio nos créditos</label>{_checkbox("skip_credits_next_ep", state.get("skip_credits_next_ep", "true"))}</div>
      <label for="skip_intro_safety_ms">Margem de segurança (ms)</label>
      {_select_options("skip_intro_safety_ms", state.get("skip_intro_safety_ms", "500"), [("0", "0 ms"), ("250", "250 ms"), ("500", "500 ms"), ("750", "750 ms"), ("1000", "1000 ms"), ("1500", "1500 ms"), ("2000", "2000 ms")])}
    </div>

    <div class="card">
      <h2>Interface, Trailers & Rede</h2>
      <div class="row"><label for="auto_setup_nimbus">Autoconfigurar Nimbus + TMDb + YouTube</label>{_checkbox("auto_setup_nimbus", state.get("auto_setup_nimbus", "true"))}</div>
      <label for="trailer_delay_secs">Espera para iniciar trailer na Home (1-10s)</label>
      <input type="number" id="trailer_delay_secs" name="trailer_delay_secs" min="1" max="10" value="{_esc(state.get("trailer_delay_secs", "1"))}">
      <label for="request_timeout">Timeout por addon (3-30s)</label>
      <input type="number" id="request_timeout" name="request_timeout" min="3" max="30" value="{_esc(state.get("request_timeout", "10"))}">
    </div>

    <button type="submit" class="btn btn-primary">Salvar Configurações</button>
  </form>
</div>
<div id="toast" class="toast"></div>
<script>
const TOKEN = {json.dumps(token)};
const BOOL_KEYS = {json.dumps(sorted(BOOL_SETTINGS))};
let pollTimer = null;

function showToast(msg, isErr) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = isErr ? "toast err" : "toast";
  el.style.display = "block";
  clearTimeout(el._t);
  el._t = setTimeout(() => {{ el.style.display = "none"; }}, 3500);
}}

async function apiPost(path, body) {{
  const res = await fetch(path + "?t=" + encodeURIComponent(TOKEN), {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify(body || {{}})
  }});
  const data = await res.json();
  if (!res.ok || data.ok === false) throw new Error(data.error || "Erro na requisição");
  return data;
}}

async function saveAll(ev) {{
  ev.preventDefault();
  const form = document.getElementById("cfg-form");
  const payload = {{}};
  for (const el of form.elements) {{
    if (!el.name) continue;
    payload[el.name] = BOOL_KEYS.includes(el.name) ? (el.checked ? "true" : "false") : el.value;
  }}
  try {{
    await apiPost("/api/save", payload);
    showToast("Configurações salvas no Kodi!");
  }} catch (e) {{
    showToast(e.message, true);
  }}
  return false;
}}

async function syncNow() {{
  try {{
    const data = await apiPost("/api/sync", {{}});
    showToast(data.message || "Addons sincronizados!");
    setTimeout(() => location.reload(), 1200);
  }} catch (e) {{
    showToast(e.message, true);
  }}
}}

async function saveAuthKey() {{
  const key = (document.getElementById("manual_auth_key").value || "").trim();
  if (!key) {{ showToast("Cole uma authKey primeiro.", true); return; }}
  try {{
    const data = await apiPost("/api/authkey", {{ authKey: key }});
    showToast(data.message || "AuthKey aplicada!");
    setTimeout(() => location.reload(), 1200);
  }} catch (e) {{
    showToast(e.message, true);
  }}
}}

async function disconnectAcct() {{
  try {{
    await apiPost("/api/disconnect", {{}});
    showToast("Conta desconectada.");
    setTimeout(() => location.reload(), 1000);
  }} catch (e) {{
    showToast(e.message, true);
  }}
}}

async function startLink() {{
  try {{
    const data = await apiPost("/api/link_start", {{}});
    const box = document.getElementById("link-box");
    box.style.display = "block";
    box.innerHTML = '<div>Código: <b>' + data.code + '</b></div>' +
      '<a class="btn btn-primary" href="' + data.link + '" target="_blank" rel="noopener">Abrir link.stremio.com/' + data.code + '</a>' +
      '<div style="font-size:0.82rem;color:#90a4ae;margin-top:6px;">Autorize no navegador e aguarde...</div>';
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async () => {{
      try {{
        const r = await fetch("/api/link_poll?t=" + encodeURIComponent(TOKEN) + "&code=" + encodeURIComponent(data.code));
        const p = await r.json();
        if (p.authorized) {{
          clearInterval(pollTimer);
          showToast(p.message || "Conta conectada!");
          setTimeout(() => location.reload(), 1200);
        }} else if (p.error) {{
          clearInterval(pollTimer);
          showToast(p.error, true);
        }}
      }} catch (err) {{}}
    }}, 2500);
  }} catch (e) {{
    showToast(e.message, true);
  }}
}}
</script>
</body>
</html>"""


class WebConfigServer:
    """In-process threaded HTTP server for LAN settings management."""

    def __init__(self, callbacks, host="0.0.0.0", port=0, token=None, public_ip=None):
        self.callbacks = callbacks
        self.token = token or secrets.token_urlsafe(8)
        self.public_ip = public_ip or get_local_ip()
        self.httpd = ThreadingHTTPServer((host, port), self._make_handler())
        self.port = self.httpd.server_address[1]
        self._thread = None

    @property
    def url(self):
        return f"http://{self.public_ip}:{self.port}/?t={self.token}"

    @property
    def qr_url(self):
        return build_qr_url(self.url)

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def _make_handler(self):
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def _check_token(self):
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                tok = (qs.get("t") or [""])[0]
                return parsed, qs, tok == server_ref.token

            def _send_json(self, code, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 1024 * 256:
                    return {}
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}

            def do_GET(self):  # noqa: N802
                parsed, qs, ok = self._check_token()
                if not ok:
                    self.send_error(403, "Invalid token")
                    return
                if parsed.path == "/":
                    state = server_ref.callbacks["get_state"]()
                    body = render_config_html(server_ref.token, state).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/api/link_poll":
                    code = (qs.get("code") or [""])[0].strip()
                    try:
                        res = server_ref.callbacks["link_poll"](code)
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(200, {"authorized": False, "error": str(exc)})
                    return
                self.send_error(404)

            def do_POST(self):  # noqa: N802
                parsed, _qs, ok = self._check_token()
                if not ok:
                    self._send_json(403, {"ok": False, "error": "Token inválido"})
                    return
                try:
                    data = self._read_json()
                    if parsed.path == "/api/save":
                        msg = server_ref.callbacks["save_settings"](data)
                        self._send_json(200, {"ok": True, "message": msg or "Salvo!"})
                        return
                    if parsed.path == "/api/sync":
                        msg = server_ref.callbacks["sync_now"]()
                        self._send_json(200, {"ok": True, "message": msg})
                        return
                    if parsed.path == "/api/authkey":
                        msg = server_ref.callbacks["set_authkey"](data.get("authKey") or "")
                        self._send_json(200, {"ok": True, "message": msg})
                        return
                    if parsed.path == "/api/disconnect":
                        server_ref.callbacks["disconnect"]()
                        self._send_json(200, {"ok": True})
                        return
                    if parsed.path == "/api/link_start":
                        info = server_ref.callbacks["link_start"]()
                        self._send_json(200, {"ok": True, **info})
                        return
                    self._send_json(404, {"ok": False, "error": "Rota não encontrada"})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})

        return _Handler


def prompt_web_config(addon_path, callbacks):
    """Start LAN web config server, display QR Code dialog in Kodi, and stop server on close."""
    server = WebConfigServer(callbacks)
    server.start()
    try:
        try:
            import xbmcgui
        except Exception:
            return False

        xml_path = (
            os.path.join(addon_path, "resources", "skins", "Default", "1080i", "WebConfigDialog.xml")
            if addon_path
            else ""
        )
        if hasattr(xbmcgui, "WindowXMLDialog") and xml_path and os.path.isfile(xml_path):
            _show_xml_dialog(xbmcgui, addon_path, server, callbacks)
        else:
            dlg = xbmcgui.Dialog()
            dlg.ok(
                "Configurar pelo Celular (QR Code)",
                f"Acesse no navegador do celular (mesma rede Wi-Fi):\n[B]{server.url}[/B]\n\nPressione OK quando terminar.",
            )
        return True
    finally:
        server.stop()


def _show_xml_dialog(xbmcgui, addon_path, server, callbacks):
    class _WebDialog(xbmcgui.WindowXMLDialog):
        def onInit(self):  # noqa: N802
            self.setProperty("webcfg.url", server.url)
            self.setProperty("webcfg.qrcode", server.qr_url)
            self.setProperty("webcfg.status", "Servidor local ativo na sua rede Wi-Fi. Escaneie o QR Code.")
            callbacks["set_status_hook"](lambda msg: self.setProperty("webcfg.status", msg))
            try:
                self.setFocusId(CLOSE_BTN_ID)
            except Exception:
                pass

        def onClick(self, control_id):  # noqa: N802
            if control_id == CLOSE_BTN_ID:
                self.close()

        def onAction(self, action):  # noqa: N802
            if action.getId() in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
                self.close()
                return
            super().onAction(action)

    dlg = _WebDialog("WebConfigDialog.xml", addon_path, "Default", "1080i")
    dlg.doModal()
    callbacks["set_status_hook"](None)
    del dlg
