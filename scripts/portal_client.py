"""Cliente mínimo del portal para verificar perfiles (canario/publicador).

Replica el flujo verificado en Xuper-KMP (NexusPortal + XuperPortalClient):
registro v3/snToken -> active de registro -> sesión active -> getSlbInfo ->
getLiveData -> GET /live/<playCode>.m3u8. Cada verificación usa un terminal
desechable nuevo (mac/androidId aleatorios), así que es idempotente y no
desaloja a ninguna instalación real.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import uuid
import urllib.request
from dataclasses import dataclass, field

try:
    from portal_crypto import decrypt_response, encrypt_request
except ImportError:  # ejecutado como paquete
    from .portal_crypto import decrypt_response, encrypt_request

SN_SALT = "ntFT65w6itH!lHCPw7D=@qnsFC5adD28"
# Sal del cliente para X-Client-Meta (constante del framework, igual que SN_SALT).
CLIENT_META_SALT = "213f24ac-14b7-4c03-a209-383ead1b014f"
RETIRED = "portal200001"
# Códigos que el portal devuelve por política de región/columna: no invalidan
# la clave, se reintentan antes de descartar el candidato.
TRANSIENT_CODES = {"portal100024"}


def _is_transient_code(code: str) -> bool:
    if code in TRANSIENT_CODES or code in ("red", "429"):
        return True
    return code.isdigit() and int(code) >= 500
UA = "okhttp/4.9.3"
# Hardware fijo, igual que el cliente KMP (el portal no lo ata a la huella real).
HARDWARE = dict(hardwareInfo="Samsung", model="SM-S908N", product="b0qksx", cpu="arm64-v8a")


class PortalError(Exception):
    def __init__(self, code: str, message: str = "", transient: bool | None = None,
                 retry_after: float = 0.0):
        super().__init__(f"{code} {message}".strip())
        self.code = str(code)
        self.message = message
        if transient is None:
            transient = _is_transient_code(self.code)
        self.transient = bool(transient)
        self.retry_after = float(retry_after or 0.0)

    @property
    def retired(self) -> bool:
        return self.code == RETIRED


@dataclass
class Candidate:
    """Un perfil comprobable: subconjunto de campos de profile.json."""
    apk_ver: str = ""           # cabecera apkVer
    apk_version: str = ""       # apkVersion en los bodies (si vacío = apk_ver)
    portal_key: str = ""
    reserve1: str = "583442714b345572434a4d5769637461545a735936413d3d"
    app_id: str = "com.android.msandroid"
    spkg_ver: str = "9"
    sys_version: str = "9"
    hosts: list = field(default_factory=list)
    registration_host: str = ""
    registration_key: str = ""
    live_column_id: int = 76182

    def __post_init__(self):
        if not self.apk_version:
            self.apk_version = self.apk_ver
        if not self.registration_key:
            self.registration_key = self.portal_key
        if not self.registration_host and self.hosts:
            self.registration_host = self.hosts[0]

    @classmethod
    def from_profile(cls, p: dict) -> "Candidate":
        keys = [p.get("portalKey")] + list(p.get("portalKeys") or [])
        return cls(
            apk_ver=str(p.get("apkVer") or ""),
            apk_version=str(p.get("apkVersion") or ""),
            portal_key=next((k for k in keys if k), ""),
            reserve1=p.get("reserve1") or cls.reserve1,
            app_id=p.get("appId") or cls.app_id,
            spkg_ver=str(p.get("spkgVer") or "9"),
            sys_version=str(p.get("sysVersion") or "9"),
            hosts=list(p.get("hosts") or []),
            registration_host=p.get("registrationHost") or "",
            registration_key=p.get("registrationKey") or "",
            live_column_id=int(p.get("liveColumnId") or 76182),
        )

    def to_profile(self, note: str) -> dict:
        return {
            "apkVer": self.apk_ver,
            "apkVersion": self.apk_version,
            "portalKey": self.portal_key,
            "reserve1": self.reserve1,
            "appId": self.app_id,
            "spkgVer": self.spkg_ver,
            "sysVersion": self.sys_version,
            "hosts": self.hosts,
            "registrationHost": self.registration_host,
            "registrationKey": self.registration_key,
            "liveColumnId": self.live_column_id,
            "note": note,
        }

    def headers(self, apk_ver: str | None = None) -> dict:
        # El portal exige X-Request-Trace (UUID v4 nuevo por petición) y
        # X-Client-Meta = md5(traceId + CLIENT_META_SALT). Sin ellas responde
        # portal200001 aunque la clave y el build sean válidos.
        trace_id = str(uuid.uuid4())
        client_meta = hashlib.md5((trace_id + CLIENT_META_SALT).encode()).hexdigest()
        return {
            "apk": self.app_id,
            "apkVer": apk_ver or self.apk_ver,
            "spkgVer": self.spkg_ver,
            "X-Request-Trace": trace_id,
            "X-Client-Meta": client_meta,
            "User-Agent": UA,
            "Content-Type": "application/json;charset=utf-8",
            "Cache-Control": "no-store",
        }


@dataclass
class Identity:
    sn: str = ""
    sn_token: str = ""
    mac: str = ""
    android_id: str = ""
    user_id: str = ""
    user_token: str = ""
    portal_code: str = ""

    @classmethod
    def fresh(cls) -> "Identity":
        mac = ":".join(f"{secrets.randbelow(256):02X}" for _ in range(6))
        return cls(mac=mac, android_id=secrets.token_hex(8))


_OPENER = None
_OPENER_PROXY = None
# Última petición a cualquier host del portal (ritmo compartido entre clientes).
_LAST_REQUEST = 0.0


def _parse_retry_after(value: str | None) -> float:
    """Retry-After en segundos (número). Si no es número, devuelve 0."""
    if not value:
        return 0.0
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        return 0.0


def _opener():
    """Abre conexiones; si PORTAL_PROXY está definido, sale por ese proxy HTTP(S).

    Algunos portales bloquean por región las IP de datacenter (GitHub Actions
    devuelve portal100024); con PORTAL_PROXY se usa una salida de región válida.
    """
    global _OPENER, _OPENER_PROXY
    proxy = (os.environ.get("PORTAL_PROXY") or "").strip()
    if proxy != _OPENER_PROXY:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else None
        _OPENER = urllib.request.build_opener(handler) if handler else urllib.request.build_opener()
        _OPENER_PROXY = proxy
    return _OPENER


def _http_full(method: str, url: str, headers: dict, body: bytes | None = None,
               timeout: int = 30) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _opener().open(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers.items())
    except urllib.error.HTTPError as e:
        try:
            hdrs = dict(e.headers.items()) if e.headers else {}
        except Exception:
            hdrs = {}
        return e.code, e.read(), hdrs


def _http(method: str, url: str, headers: dict, body: bytes | None = None,
          timeout: int = 30) -> tuple[int, bytes]:
    status, raw, _hdrs = _http_full(method, url, headers, body, timeout)
    return status, raw


def _decrypt_data(root: dict, key: str) -> dict:
    """Como PortalCodec.decodeResponse: returnCode!=0 -> error; data hex -> descifrar."""
    code = str(root.get("returnCode", "0"))
    if code not in ("0", ""):
        raise PortalError(code, str(root.get("errorMessage", "")))
    out = dict(root)
    data = root.get("data")
    if isinstance(data, str) and len(data) > 20 and re.fullmatch(r"[0-9a-fA-F]+", data):
        try:
            out["data"] = json.loads(decrypt_response(data, key))
        except Exception:
            pass  # data plano ilegible: se devuelve tal cual
    return out


class PortalClient:
    """Verificación de un Candidate contra el portal real, paso a paso."""

    def __init__(self, cand: Candidate, spacing: float = 2.0, log=print):
        self.c = cand
        self.spacing = spacing
        self.log = log
        self.ident = Identity.fresh()
        self._last = 0.0
        self._reg_host = cand.registration_host or (cand.hosts[0] if cand.hosts else "")
        self._data_host = cand.hosts[0] if cand.hosts else ""

    def _wait(self):
        if self.spacing:
            global _LAST_REQUEST
            now = time.monotonic()
            last = max(self._last, _LAST_REQUEST)
            dt = now - last
            if dt < self.spacing:
                time.sleep(self.spacing - dt)
                now = time.monotonic()
            self._last = now
            _LAST_REQUEST = now

    # -- transporte ------------------------------------------------------
    def _post(self, host: str, path: str, body_json: str, key: str,
              apk_ver: str | None = None, raw: bool = False) -> dict:
        self._wait()
        body = body_json if raw else body_json
        try:
            status, raw_body, hdrs = _http_full("POST", f"https://{host}{path}",
                                                self.c.headers(apk_ver), body.encode("utf-8"))
        except Exception as e:
            raise PortalError("red", f"{type(e).__name__} en {host}{path}: {e}",
                              transient=True) from e
        if status not in (200, 201):
            retry_after = 0.0
            for k, v in hdrs.items():
                if k.lower() == "retry-after":
                    retry_after = _parse_retry_after(v)
                    break
            raise PortalError(str(status), f"HTTP {status} en {host}{path}",
                              retry_after=retry_after)
        text = raw_body.decode("utf-8", "replace")
        try:
            root = json.loads(text)
        except Exception as e:
            raise PortalError("protocolo", f"respuesta no JSON en {path}: {text[:80]}") from e
        return _decrypt_data(root, key)

    def _common(self, portal_code: str) -> dict:
        c = self.c
        return {
            "loginType": "2", "appLanguage": "es", "apkVersion": c.apk_version,
            "sysVersion": c.sys_version, "appId": c.app_id,
            **HARDWARE, "B29": "", "portalCode": portal_code,
            "deviceToken": "", "sn": self.ident.sn, "drmId": "", "sdkVer": 28,
        }

    def _post_bean(self, host: str, path: str, bean: dict, portal_code: str) -> dict:
        merged = {**bean, **self._common(portal_code)}  # como el cliente: common gana
        body = encrypt_request(json.dumps(merged, separators=(",", ":"),
                                          ensure_ascii=False), self.c.portal_key)
        return self._post(host, path, body, self.c.portal_key)

    # -- sonda barata ----------------------------------------------------
    def config_get_ok(self) -> bool:
        """config/get plano: code 200 + data descifrable = host+clave+appId+build válidos.

        No crea cuenta. Ojo: en el perfil clásico responde con la misma clave;
        si el endpoint no existe en ese grupo, devuelve False y la verificación
        completa decide. Prueba todos los hosts del candidato.
        """
        if not self.c.portal_key:
            return False
        for host in (self.c.hosts or []):
            try:
                payload = json.dumps({"moduleName": "ApkConfig", "groupName": self.c.app_id},
                                     separators=(",", ":"))
                body = encrypt_request(payload, self.c.portal_key)
                self._wait()
                status, raw_body = _http("POST", f"https://{host}/api/portalCore/config/get",
                                         self.c.headers(), body.encode("utf-8"))
                if status != 200:
                    continue
                root = json.loads(raw_body.decode("utf-8", "replace"))
                if str(root.get("code")) != "200":
                    continue
                data = root.get("data")
                if isinstance(data, str) and re.fullmatch(r"[0-9a-fA-F]+", data or ""):
                    decrypt_response(data, self.c.portal_key)  # debe descifrar
                return True
            except Exception:
                continue
        return False

    # -- cadena completa -------------------------------------------------
    def _seal(self) -> str:
        i = self.ident
        body = {
            "androidId": i.android_id, "board": "SM8850-AC", "brand": "Nubia",
            "cpuAbi": HARDWARE["cpu"], "cpuId": "", "device": HARDWARE["model"],
            "diskInfo": "", "display": "Nubia-user 9.0.0 20171130.276299 release-keys",
            "etheMac": "02:00:00:00:00:00",
            "fingerprint": f"Nubia/Nubia/{HARDWARE['model']}:9/dev03041042:user/release-keys",
            "gatewayMac": "02:00:00:00:01:00", "hardware": HARDWARE["hardwareInfo"],
            "host": "dev", "manufacturer": "Nubia", "ramSize": "6,24 GB",
            "romSize": "34,57 GB", "se": ":".join(
                f"{secrets.randbelow(256):02X}" for _ in range(20)),
            "serialNumber": "unknown", "tags": "release-keys", "verId": "PI",
            "wifiMac": i.mac, "loginType": "3", "appLanguage": "es",
            "apkVersion": self.c.apk_version, "sysVersion": self.c.sys_version,
            "appId": self.c.app_id, "hardwareInfo": HARDWARE["hardwareInfo"],
            "model": HARDWARE["model"], "product": HARDWARE["product"],
            "cpu": HARDWARE["cpu"], "deviceToken": "", "reserve1": self.c.reserve1,
            "sn": "", "drmId": "",
        }
        return json.dumps(body, separators=(",", ":"), ensure_ascii=False)

    def register(self) -> None:
        c, i = self.c, self.ident
        root = self._post(self._reg_host, "/api/portalCore/v3/snToken",
                          encrypt_request(self._seal(), c.registration_key),
                          c.registration_key, raw=True)
        data = root.get("data") if isinstance(root.get("data"), dict) else root
        token = data.get("snToken") or root.get("snToken")
        if not token:
            raise PortalError("protocolo", "respuesta sin snToken")
        i.sn_token = token
        i.sn = hashlib.md5((token + SN_SALT).encode()).hexdigest()
        registro = {
            "channel": "default", "macAddr": i.mac, "snToken": token,
            "loginType": "3", "appLanguage": "es", "apkVersion": c.apk_version,
            "sysVersion": c.sys_version, "appId": c.app_id,
            "hardwareInfo": HARDWARE["hardwareInfo"], "model": HARDWARE["model"],
            "product": HARDWARE["product"], "cpu": HARDWARE["cpu"],
            "deviceToken": "", "reserve1": c.reserve1, "sn": i.sn, "drmId": "",
        }
        root = self._post(self._reg_host, "/api/portalCore/v8/active",
                          encrypt_request(json.dumps(registro, separators=(",", ":"),
                                                     ensure_ascii=False),
                                          c.registration_key),
                          c.registration_key, raw=True)
        data = root.get("data") if isinstance(root.get("data"), dict) else {}
        i.user_id, i.user_token = str(data.get("userId", "")), str(data.get("userToken", ""))

    def session(self) -> None:
        c, i = self.c, self.ident
        body = {
            "authCode": "", "authVersion": "", "channel": "default",
            "macAddr": i.mac, "matadata": "", "openNum": 601,
            "reserve1": c.reserve1, "signdata": "", "snToken": i.sn_token,
            "loginType": "2", "appLanguage": "es", "apkVersion": c.apk_version,
            "sysVersion": c.sys_version, "appId": c.app_id,
            "hardwareInfo": HARDWARE["hardwareInfo"], "model": HARDWARE["model"],
            "product": HARDWARE["product"], "cpu": HARDWARE["cpu"],
            "B29": "", "deviceToken": "", "sn": i.sn, "drmId": "", "sdkVer": 28,
            "portalCode": "",
        }
        root = self._post(self._data_host, "/api/portalCore/v8/active",
                          encrypt_request(json.dumps(body, separators=(",", ":"),
                                                     ensure_ascii=False), c.portal_key),
                          c.portal_key, raw=True)
        data = root.get("data") if isinstance(root.get("data"), dict) else {}
        i.user_id, i.user_token = str(data.get("userId", "")), str(data.get("userToken", ""))
        # El portal clásico no trae `portalCode` suelto: viene en portalCodeList[0].
        pcl = data.get("portalCodeList") or []
        i.portal_code = str(data.get("portalCode") or (pcl[0].get("portalCode") if pcl else "") or "")
        if not i.user_id or not i.user_token:
            raise PortalError("protocolo", "respuesta sin sesión (userId/userToken)")

    def slb(self) -> list:
        bean = {
            "appParams": "", "appVer": self.c.apk_version, "encMediaSupported": 1,
            "hasPay": "0", "lang": "es",
            "liveCodeList": [f"{self.ident.portal_code}_live"],
            "pipFlag": "0", "reserve1": self.c.reserve1, "type": "merge",
            "userId": self.ident.user_id, "userIdentity": "1",
            "userToken": self.ident.user_token,
        }
        root = self._post_bean(self._data_host, "/api/portalCore/v15/getSlbInfo",
                               bean, self.ident.portal_code)
        data = root.get("data") if isinstance(root.get("data"), dict) else {}
        return data.get("cdn_list") or []

    def live(self) -> list:
        bean = {
            "columnId": self.c.live_column_id, "dataVersion": "", "expireTimeStr": "",
            "pageNum": 1, "pageSize": 3000,
            "userId": self.ident.user_id, "userToken": self.ident.user_token,
        }
        root = self._post_bean(self._data_host, "/api/portalCore/v6/getLiveData",
                               bean, self.ident.portal_code)
        data = root.get("data") if isinstance(root.get("data"), dict) else {}
        return data.get("channelList") or []

    def stream_ok(self, cdn_list: list, channels: list, tries: int = 6) -> bool:
        """GET /live/<playCode>.m3u8 200 con Content-Auth/Content-License del CDN sano."""
        by_type = {}
        for cdn in cdn_list:
            if str(cdn.get("cdn_type")) == "1":
                continue  # el tipo 1 está muerto (playlist 403), ver skill §8.3
            auth = next((u.get("url") for u in (cdn.get("url_list") or [])
                         if str(u.get("tag", "free")) == "free" and u.get("url")), None)
            main = cdn.get("main_addr") or ""
            host = re.sub(r"^https?://", "", main).split("/")[0]
            if auth and host:
                by_type[str(cdn.get("cdn_type"))] = (host, auth)
        tried = 0
        for ch in channels:
            for addr in ch.get("liveAddressList") or []:
                hit = by_type.get(str(addr.get("cdnType")))
                if not hit or not addr.get("playCode"):
                    continue
                host, auth = hit
                self._wait()
                status, body = _http("GET", f"http://{host}/live/{addr['playCode']}.m3u8", {
                    "User-Agent": "Ranger/4.9.4-17294ac0",
                    "App": "com.android.msandroid",
                    "App-Version": "49902",
                    "Content-Auth": auth,
                    "Content-License": addr.get("license") or "",
                })
                tried += 1
                if status == 200 and body[:7] == b"#EXTM3U":
                    self.log(f"stream OK: {ch.get('name')} ({host})")
                    return True
                if tried >= tries:
                    return False
        return False

    def _host_pairs(self) -> list[tuple[str, str]]:
        """Pares (host de registro, host de datos); el primero es el del perfil."""
        c = self.c
        reg0 = c.registration_host or (c.hosts[0] if c.hosts else "")
        pairs: list[tuple[str, str]] = []
        for i, h in enumerate(c.hosts or []):
            pair = (reg0 if i == 0 and reg0 else h, h)
            if pair[0] and pair[1] and pair not in pairs:
                pairs.append(pair)
        if not pairs and reg0:
            pairs.append((reg0, reg0))
        return pairs

    def verify_full(self, min_channels: int = 500, check_stream: bool = True,
                    retries: int = 3, retry_wait: float = 5.0) -> dict:
        """Cadena completa con reintentos y hosts alternativos.

        - Error retirada (portal200001) o de protocolo: falla al momento.
        - Error pasajero (portal100024, red, HTTP 5xx/429): reintenta hasta
          `retries` veces con terminal nuevo y después prueba el siguiente host.
        """
        pairs = self._host_pairs()
        if not pairs:
            raise PortalError("protocolo", "candidato sin hosts")
        last = None
        for idx, (reg_host, data_host) in enumerate(pairs):
            self._reg_host, self._data_host = reg_host, data_host
            for attempt in range(1, max(1, retries) + 1):
                self.ident = Identity.fresh()
                try:
                    return self._verify_once(min_channels, check_stream)
                except PortalError as e:
                    last = e
                    if e.retired or not e.transient:
                        raise
                    wait = max(retry_wait, min(e.retry_after, 60.0))
                    if attempt < retries:
                        self.log(f"  error pasajero {e.code} en {data_host}; "
                                 f"reintento {attempt + 1}/{retries} en {wait:g}s")
                        if wait > 0:
                            time.sleep(wait)
                    elif idx + 1 < len(pairs):
                        if wait > 0:
                            time.sleep(wait)
                        self.log(f"  {data_host} sigue rechazando ({e.code}); "
                                 f"probando host {pairs[idx + 1][1]}")
        if last is not None:
            raise last
        raise PortalError("protocolo", "sin intentos de verificación")

    def _verify_once(self, min_channels: int = 500, check_stream: bool = True) -> dict:
        """Una pasada de la cadena completa. Devuelve resumen; lanza PortalError."""
        self.log("paso 1/5: registro v3/snToken + active de registro")
        self.register()
        self._wait()
        self.log("paso 2/5: sesión v8/active")
        self.session()
        self.log(f"sesión OK: portalCode={self.ident.portal_code}")
        self._wait()
        self.log("paso 3/5: getSlbInfo")
        cdn_list = self.slb()
        if not cdn_list:
            raise PortalError("protocolo", "getSlbInfo sin cdn_list")
        self._wait()
        self.log("paso 4/5: getLiveData")
        channels = self.live()
        if len(channels) < min_channels:
            raise PortalError("protocolo", f"getLiveData devolvió {len(channels)} canales (<{min_channels})")
        summary = {"portalCode": self.ident.portal_code, "channels": len(channels),
                   "cdns": len(cdn_list)}
        if check_stream:
            self.log("paso 5/5: stream /live/<playCode>.m3u8")
            if not self.stream_ok(cdn_list, channels):
                raise PortalError("stream", "ningún stream respondió 200 #EXTM3U")
            summary["stream"] = True
        return summary
