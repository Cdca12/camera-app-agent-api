"""Loopback-only ONVIF camera setup for the Sentry Mac test agent."""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import os
import secrets
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape
from urllib.parse import quote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from PIL import Image
from requests.auth import HTTPDigestAuth

from credential_store import encrypt_local_secret
from database import database_connection, get_store_by_code
from sentry_sync import SentryInventorySync


def _element(root: ET.Element, name: str) -> ET.Element | None:
    return next((item for item in root.iter() if item.tag.rsplit('}', 1)[-1] == name), None)


def _onvif_call(url: str, action: str, body: str, username: str, password: str,
                *, authenticated: bool = True) -> ET.Element:
    step = action.rsplit('/', 1)[-1]
    created = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    nonce = os.urandom(16)
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    header = f'''<wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"><wsse:UsernameToken><wsse:Username>{escape(username)}</wsse:Username><wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</wsse:Password><wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</wsse:Nonce><wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>'''
    security = f'<s:Header>{header}</s:Header>' if authenticated else ''
    payload = f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">{security}<s:Body>{body}</s:Body></s:Envelope>'
    try:
        response = requests.post(url, data=payload.encode(), timeout=5,
                                 headers={'Content-Type': f'application/soap+xml; charset=utf-8; action="{action}"'},
                                 auth=HTTPDigestAuth(username, password) if authenticated else None)
        root = ET.fromstring(response.content)
    except requests.Timeout as error:
        raise ValueError(f'La cámara no respondió a {step} a tiempo. Intenta de nuevo.') from error
    except requests.RequestException as error:
        if step == 'GetCapabilities':
            print(f'ONVIF local GetCapabilities: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
        raise ValueError(f'No se pudo conectar con ONVIF durante {step}. Comprueba la dirección y el puerto.') from error
    except ET.ParseError as error:
        raise ValueError(f'La cámara devolvió una respuesta ONVIF inválida durante {step}.') from error
    if response.status_code >= 400 or _element(root, 'Fault') is not None:
        raise ValueError(f'ONVIF rechazó {step}. Comprueba el usuario y la contraseña de la cámara.')
    return root


def _stream_uri(host: str, port: int, username: str, password: str) -> str:
    address = ipaddress.ip_address(host)
    if not isinstance(address, ipaddress.IPv4Address) or not address.is_private or address.is_loopback or address.is_link_local:
        raise ValueError('Escribe una dirección IPv4 privada de tu red local.')
    device = f'http://{host}:{port}/onvif/device_service'
    capabilities = _onvif_call(device, 'http://www.onvif.org/ver10/device/wsdl/GetCapabilities',
                               '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:Category>Media</tds:Category></tds:GetCapabilities>', username, password,
                               authenticated=False)
    media = _element(capabilities, 'Media')
    xaddr = _element(media, 'XAddr') if media is not None else None
    media_url = xaddr.text if xaddr is not None and xaddr.text else f'http://{host}:{port}/onvif/media_service'
    parts = urlsplit(media_url)
    media_url = urlunsplit((parts.scheme, f'{host}:{parts.port or port}', parts.path, '', ''))
    profiles = _onvif_call(media_url, 'http://www.onvif.org/ver10/media/wsdl/GetProfiles',
                           '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>', username, password)
    profile = _element(profiles, 'Profiles')
    if profile is None or not profile.attrib.get('token'):
        raise ValueError('La cámara no devolvió un perfil de video.')
    token = profile.attrib['token']
    stream = _onvif_call(media_url, 'http://www.onvif.org/ver10/media/wsdl/GetStreamUri',
                         f'<trt:GetStreamUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl"><trt:StreamSetup><tt:Stream xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream><tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema"><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup><trt:ProfileToken>{escape(token)}</trt:ProfileToken></trt:GetStreamUri>', username, password)
    uri = _element(stream, 'Uri')
    if uri is None or not uri.text or urlsplit(uri.text).scheme != 'rtsp':
        raise ValueError('La cámara no devolvió una dirección RTSP.')
    parts = urlsplit(uri.text)
    netloc = f'{quote(username, safe="")}:{quote(password, safe="")}@{host}:{parts.port or 8554}'
    return urlunsplit(('rtsp', netloc, parts.path, parts.query, ''))


def _capture(uri: str) -> bytes:
    try:
        result = subprocess.run(['/opt/homebrew/bin/ffmpeg', '-hide_banner', '-loglevel', 'error',
                                 '-rtsp_transport', 'tcp', '-i', uri, '-frames:v', '1',
                                 '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=12, check=False)
        if result.returncode or not result.stdout:
            raise ValueError('La cámara respondió, pero no entregó una imagen. Revisa la contraseña y la señal.')
        image = Image.open(io.BytesIO(result.stdout))
        image.thumbnail((640, 480))
        output = io.BytesIO()
        image.convert('RGB').save(output, 'JPEG', quality=76)
        return output.getvalue()
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('No se pudo obtener una imagen RTSP dentro del tiempo de espera.') from error


class CameraInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=7, max_length=15)
    onvif_port: int = Field(default=5000, ge=1, le=65535)
    username: str = Field(default='admin', min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


def build_app(database_path: Path, store_code: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    csrf = secrets.token_urlsafe(32)
    pending: dict[str, tuple[CameraInput, str, bytes]] = {}

    def check(request: Request) -> None:
        if request.headers.get('host') != '127.0.0.1:8765':
            raise HTTPException(403)
        if request.method != 'GET' and (request.headers.get('origin') != 'http://127.0.0.1:8765' or request.headers.get('x-sentry-local-token') != csrf):
            raise HTTPException(403)

    @app.get('/', response_class=HTMLResponse)
    def page(request: Request):
        check(request)
        return SETUP_HTML.replace('__TOKEN__', csrf)

    @app.post('/test')
    def test_camera(values: CameraInput, request: Request):
        check(request)
        try:
            uri = _stream_uri(values.host, values.onvif_port, values.username, values.password)
            image = _capture(uri)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        ticket = secrets.token_urlsafe(24)
        pending.clear()
        pending[ticket] = (values, uri, image)
        return {'ticket': ticket, 'preview': 'data:image/jpeg;base64,' + base64.b64encode(image).decode()}

    @app.post('/save')
    def save_camera(payload: dict, request: Request):
        check(request)
        record = pending.pop(str(payload.get('ticket', '')), None)
        if record is None:
            raise HTTPException(422, 'Primero comprueba la imagen de la cámara.')
        values, uri, image = record
        store = get_store_by_code(store_code, database_path)
        if not store:
            raise HTTPException(404, 'La tienda local no está configurada.')
        with database_connection(database_path) as connection:
            if connection.execute('SELECT 1 FROM camera_source_connections WHERE host=?', (values.host,)).fetchone():
                raise HTTPException(409, 'Esta cámara ya está configurada en este equipo.')
            channels = [int(row[0]) for row in connection.execute('SELECT channel FROM camera_sources WHERE store_id=?', (store['id'],)) if str(row[0]).isdigit()]
            channel = max(channels, default=0) + 1
            source_id = str(uuid.uuid4())
            connection.execute('INSERT INTO camera_sources(source_id,store_id,name,channel,thumbnail_jpeg) VALUES(?,?,?,?,?)',
                               (source_id, store['id'], values.name.strip(), str(channel), image))
            connection.execute('INSERT INTO camera_source_connections(source_id,host,onvif_port,rtsp_uri,username,password_ciphertext) VALUES(?,?,?,?,?,?)',
                               (source_id, values.host, values.onvif_port,
                                uri.replace(f'{quote(values.username, safe="")}:{quote(values.password, safe="")}@', ''),
                                values.username, encrypt_local_secret(values.password, database_path)))
            connection.commit()
        synced = SentryInventorySync(database_path).sync_once()
        return {'name': values.name.strip(), 'channel': channel, 'synced': synced}

    return app


SETUP_HTML = '''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Sentry · Configurar cámara nueva</title><style>
:root{font-family:Inter,system-ui,sans-serif;color:#233a33;background:#f4f6f3}*{box-sizing:border-box}body{margin:0}header{background:#182629;color:white;padding:24px max(24px,calc((100% - 720px)/2))}header span{color:#a8c9c2}main{max-width:720px;margin:45px auto;padding:0 20px}h1{font-size:32px;margin:0 0 8px}p{color:#62796f;line-height:1.55}.card{background:white;border:1px solid #d6e3dc;border-radius:18px;padding:28px;margin-top:24px}label{display:grid;gap:8px;margin:16px 0;font-weight:600}input{width:100%;padding:13px;border:1px solid #bdd1c5;border-radius:9px;font:inherit}button{padding:14px 22px;border:0;border-radius:10px;background:#236b5c;color:white;font:inherit;font-weight:700;cursor:pointer}button:disabled{opacity:.5;cursor:wait}.secondary{background:white;color:#236b5c;border:1px solid #a6c7ba}img{max-width:100%;border-radius:12px}#result{margin-top:20px}#result.error{color:#a53e3e}#preview{display:none;margin:20px 0}#save{display:none}a{color:#236b5c}
</style></head><body><header><strong>Sentry</strong><br><span>Configuración local · Depa Carlos</span></header><main><h1>Configurar cámara nueva</h1><p>La contraseña y el video permanecen en esta Mac. Sentry recibirá sólo el nombre y una miniatura para elegir la cámara.</p><section class="card"><label>Nombre de la cámara<input id="name" value="Security Camera" maxlength="100"></label><label>Dirección local<input id="host" value="192.168.0.108"></label><label>Puerto ONVIF<input id="port" type="number" value="5000"></label><label>Usuario ONVIF<input id="username" value="admin" autocomplete="username"></label><label>Contraseña ONVIF<input id="password" type="password" autocomplete="new-password"></label><button id="test">Comprobar imagen</button><div id="result" role="status"></div><img id="preview" alt="Imagen comprobada de la cámara"><button id="save">Guardar en el equipo local</button></section><p><a href="https://sentry-frontend-test-two.vercel.app/#cameras">Volver a Cámaras en Sentry Test</a></p></main><script>
const token='__TOKEN__';let ticket=null;const el=id=>document.getElementById(id);const status=(msg,error=false)=>{el('result').textContent=msg;el('result').className=error?'error':''};async function post(path,body){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Sentry-Local-Token':token},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(data.detail||'No se pudo completar la operación.');return data}el('test').onclick=async()=>{el('test').disabled=true;el('save').style.display='none';el('preview').style.display='none';status('Comprobando la señal…');try{const data=await post('/test',{name:el('name').value.trim(),host:el('host').value.trim(),onvif_port:Number(el('port').value),username:el('username').value.trim(),password:el('password').value});ticket=data.ticket;el('preview').src=data.preview;el('preview').style.display='block';el('save').style.display='inline-block';status('Imagen comprobada. Revisa la vista antes de guardar.')}catch(error){status(error.message,true)}finally{el('test').disabled=false}};el('save').onclick=async()=>{el('save').disabled=true;try{const data=await post('/save',{ticket});el('password').value='';el('save').style.display='none';status(data.synced?`${data.name} guardada y disponible en Sentry. Vuelve a la pestaña de Cámaras para añadirla.`:`${data.name} guardada en esta Mac. Vuelve a Cámaras en un momento para añadirla.`)}catch(error){status(error.message,true)}finally{el('save').disabled=false}};
</script></body></html>'''
