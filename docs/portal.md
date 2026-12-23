# El portal Xuper: cadena, errores y tráfico

Documento basado solo en el código y los tests de `xuper-profile` y de
Xuper-KMP (`XuperPortalClient.kt`, `PortalCodec.kt`, `PortalProfile.kt`,
`SessionManager.kt`, `StreamBuilder.kt`, `docs/lote0-diagnostico.md`). No se
ha sondeado el portal para escribirlo.

## Cifrado y cabeceras

- Los cuerpos van cifrados: `hex(ascii(base64-sun(3DES-ECB-PKCS5(json))))` con
  la clave del portal (48 hex = 24 bytes, o base64-sun de la sign key).
  Las respuestas se descifran igual; `returnCode` distinto de `0` es error.
- Cabeceras de toda petición de portal:
  `apk` (appId), `apkVer` (build interno, p. ej. 43404), `spkgVer`,
  `User-Agent: okhttp/4.9.3`, `Content-Type: application/json;charset=utf-8`,
  `Cache-Control: no-store`, `X-Request-Trace` (UUID v4 nuevo por petición) y
  `X-Client-Meta` = `md5(traceId + 213f24ac-14b7-4c03-a209-383ead1b014f)`. Sin
  estas dos cabeceras el portal responde `portal200001` aunque la clave y el
  build sean válidos (verificado el 2026-12-23).
- Campos comunes que el cliente añade a cada body: `loginType`, `appLanguage`,
  `apkVersion`, `sysVersion`, `appId`, `hardwareInfo`, `model`, `product`,
  `cpu`, `B29`, `portalCode`, `deviceToken`, `sn`, `drmId`, `sdkVer`.
- En el perfil clásico (TV) la cabecera `apkVer` y el `apkVersion` del body
  pueden diferir (43404 frente a 49902). La puerta de versión decide solo por
  la cabecera `apkVer`, y acepta un valor exacto.

## Cadena de verificación

1. **`POST /api/portalCore/config/get`** — sonda barata, sin cuenta.
   Body plano cifrado `{"moduleName":"ApkConfig","groupName":<appId>}`.
   Señal de aceptación: HTTP 200, `code == "200"` y `data` descifrable con la
   clave. No todos los grupos lo exponen; si no existe, la verificación
   completa decide.
2. **`POST /api/portalCore/v3/snToken`** (host de registro) — registra un
   terminal nuevo y devuelve `snToken`. El `sn` se deriva como
   `md5(snToken + sal)`. Requiere clave de registro, build y `appId` válidos.
3. **`POST /api/portalCore/v8/active`** (host de registro) —
   `visit_register`: envía `snToken`, `macAddr`, `sn`, `reserve1` y datos de
   hardware; devuelve `userId`/`userToken`.
4. **`POST /api/portalCore/v8/active`** (host de datos) — sesión: envía
   `snToken` y `sn` con la clave del portal; devuelve `userId`, `userToken` y
   `portalCode` (o `portalCodeList[0].portalCode`).
5. **`POST /api/portalCore/v15/getSlbInfo`** — CDNs (`cdn_list`) y parámetros
   de reproducción. Se pide con la sesión; `liveCodeList` lleva
   `<portalCode>_live`.
6. **`POST /api/portalCore/v6/getLiveData`** — catálogo de canales
   (`channelList`). El perfil exige al menos 500 canales; el perfil clásico
   medido da ~1036.
7. **`GET http://<host-cdn>/live/<playCode>.m3u8`** — prueba de stream.
   Cabeceras `User-Agent: Ranger/4.9.4-17294ac0`, `App`,
   `App-Version`, `Content-Auth` (URL firmada del CDN `free`) y
   `Content-License`. Se ignoran CDN de `cdn_type == "1"` (playlist 403).
   Éxito = HTTP 200 y cuerpo que empieza por `#EXTM3U`.

## Códigos de error y señales de límite

| Código / señal | Significado | Tratamiento |
| --- | --- | --- |
| `portal200001` (`版本已停止使用`) | Build o clave retirados (`v3/snToken` o `v8/active`). También sale con body cifrado con clave rotada. | Determinista. Descartar candidato; la clave retirada pasa a `retiredKeys` (`state.json`) para no repetirla. |
| `portal100024` (`所在区域为黑名单，栏目不可见`) | Política de región/columna (p. ej. IP de datacenter). | Pasajero: reintentar con terminal nuevo y luego con otro host. Salida 3 si no se resuelve. |
| `aaa100080` (`snToken已经失效`) y `portal200003/200004`, `401/403/409` | Sesión caducada o sustituida (códigos «kick»). | En el cliente: refrescar sesión y reintentar una vez. En la verificación: terminal nuevo. |
| `portal100002` (`栏目信息不存在`) | Columna VOD renumerada. | Solo afecta a VOD; no a la verificación base. |
| `portal100083` | Sin raíz de columnas. | Error del portal; no invalida la clave. |
| HTTP `429` | Límite de tasa. | Pasajero; respetar `Retry-After` si viene en la cabecera (tope 60 s) y espaciar. |
| HTTP `5xx`, `red`, timeout | Fallo de red/servidor. | Pasajero; reintentar con espera y luego otro host. |
| HTTP `400` u otro 4xx sin código | Error determinista. | No reintentar. |

La app no documenta un límite explícito aparte de HTTP 429. El cliente KMP
usa bloques paralelos de 16 builds solo para recuperación de versión; este
script usa peticiones en serie, como la app normal.

## Patrón de tráfico de la app real

- Hosts: se toma el primero del perfil para datos; el registro usa
  `registrationHost` (si falta, el primero de `hosts`). Si el primero falla o
  rechaza, se prueba el siguiente de `hosts`. Ambos son HTTPS con el mismo
  path `/api/portalCore/...`; el stream va por HTTP al host del CDN.
- Identidad: cada instalación genera `mac` y `androidId` aleatorios; el `sn`
  sale del `snToken`. El script crea un terminal desechable por verificación,
  así que no desaloja a instalaciones reales.
- Hardware: fijo (`Samsung`, `SM-S908N`, `b0qksx`, `arm64-v8a`), igual que el
  cliente KMP.
- Tiempos: la app pide perfil remoto (`profile.json`) al arrancar y ante
  `portal200001`; refresca sesión cada 30 min (config `refreshMinutes`), con
  enfriamiento de 30 s tras un fallo de recuperación. Las pruebas live de
  Xuper-KMP esperan 2–3 s entre peticiones.
- La app no hace `config/get` en su flujo normal: es una sonda de
  verificación barata de este proyecto.

## Decisión de sondeo en `actualizar_perfil.py`

1. `HEAD` a `ultima.apk` (Mi Hogar) comparando ETag, Last-Modified, longitud
   y URL final con `state.json`. Sin cambio verificado y sin huella
   pendiente: no se descarga ni se sondea nada. Primera vez: línea base.
2. Se descarga el APK solo si cambió la huella o hay huella pendiente. Se
   extraen claves y builds del APK; si no hay material nuevo, no se sondea
   el portal (salida 2).
3. Candidatos en orden: (0) perfil vigente tal cual, (1) forma vigente con
   claves/builds extraídos, (2) otras formas conocidas. Se omiten claves
   retiradas. Tope de 80 candidatos.
4. Por cada candidato en serie: sonda `config/get` (espera 1.2 s compartida
   entre candidatos). Si pasa, **se verifica la cadena completa en ese
   momento** (espera 2 s, hasta 3 intentos por host con terminal nuevo y
   `Retry-After` respetado); si funciona, se detiene y no prueba más
   candidatos. Si falla de forma determinista, sigue con el siguiente; si es
   pasajera, reintenta y prueba otro host.
5. Si ningún candidato pasó `config/get`, se prueba la cadena completa en los
   3 primeros candidatos (el vigente va primero). Si un candidato ya se probó
   en la misma ejecución, no se repite.
6. Si nada pasa, se reverifica el perfil vigente reutilizando el resultado ya
   obtenido si se probó antes. Si sigue vivo, salida 0 sin tocar
   `profile.json`; si el fallo es pasajero, salida 3 sin avanzar la huella; si
   es determinista, salida 1 y avanza la línea base.
