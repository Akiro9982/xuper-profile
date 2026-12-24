# xuper-profile

Perfil de conexión Xuper (build + clave vigentes), publicado en
<https://akiro9982.github.io/xuper-profile/profile.json>. Las apps lo descargan
al arrancar y ante un `portal200001`, y solo adoptan combinaciones que el
portal acepta.

## Automatización

Hay dos caminos:

- **GitHub Actions** (`.github/workflows/update-webos-profile.yml`): corre cada
  hora y en manual (`workflow_dispatch`). Ejecuta
  `python scripts/actualizar_perfil.py --source webos --confiar-fuente`. Si
  `profile.json` cambia, hace commit y push a `main`; si no cambia, no commitea.
- **Local (Windows)**: verifica contra el portal de verdad (ver abajo).

### Modo de confianza (`--confiar-fuente`)

La fuente pública webOS (`magis.js` del repo
`cristianco7/XUPER-HYDRA-PORT-WEBOS`) trae los 10 hosts, `portalCode=masnew`,
`appId=com.android.msandroid`, `apkVer=49920`, la clave y la sal
(`CLIENT_META_SALT`). El script exige todos esos datos; si falta algo o no
coincide, aborta con un mensaje claro y no publica nada.

El workflow de GitHub usa `--confiar-fuente` porque la IP del runner de GitHub
está bloqueada por región: el portal responde `portal100024` siempre. En este
modo el script escribe `profile.json` con los datos extraídos de la fuente
pública **sin sondear el portal**, en el formato actual del archivo, deja el
origen en el log y no escribe ni commitea si no hay cambios.

`--confiar-fuente` solo es válido junto con `--source webos`. El uso local sin
la opción sigue verificando contra el portal como siempre.

### Respaldo local con la fuente webOS

En el uso local sin `--confiar-fuente` (`--source mihogar` o
`--source auto --fallback-market`, que es como corre el actualizador local), el
script mantiene el orden Mi Hogar → market. Si Mi Hogar no trae material nuevo
(misma clave y mismos hosts que el perfil actual), no cambia o falla, y el
market tampoco aporta nada, prueba como **respaldo** el candidato de la fuente
pública webOS (`magis.js`) con el helper compartido.

Ese candidato se verifica contra el portal igual que cualquier otro. Solo se
publica si el portal lo valida y aporta algo nuevo: clave, build o hosts
distintos a los del perfil actual. Si la fuente webOS no baja o no se puede
extraer, se registra en el log y el script sigue su comportamiento normal. El
modo `--source webos --confiar-fuente` y el workflow no cambian: no sondean el
portal.

### Local (Windows)

- **`actualizar_local.py`**: ejecuta
  `scripts/actualizar_perfil.py --source mihogar --fallback-market` y muestra
  un resumen corto. Si `profile.json` cambió y quedó verificado, hace commit y
  push a `main`. Si no cambió nada, no hace commit.
- **`actualizar_local.bat`**: doble clic para ejecutarlo; sirve para el
  Programador de tareas de Windows.
- **Búsqueda de git**: el script busca `git.exe` en el `PATH` y, si no está,
  en las rutas habituales de Windows (Program Files, `%LOCALAPPDATA%`,
  GitHub Desktop y el git incluido en Freebuff). Si no lo encuentra, avisa y
  termina sin error grave: el perfil ya quedó verificado en local.

Códigos de salida del script base: `0` verificado o sin cambios, `1` fallo
determinista, `2` APK sin material nuevo, `3` fallo pasajero (se reintenta).

Flujo de verificación (detalle en [`docs/portal.md`](docs/portal.md)):

1. `HEAD` a `ultima.apk`; si la huella no cambió y no hay nada pendiente, no
   se descarga ni se sondea el portal.
2. Se extraen claves y builds del APK. Si no hay material nuevo, no se sondea
   (salida 2).
3. Candidatos en serie, con el perfil vigente primero. Por cada uno se hace
   la sonda barata `config/get`; en cuanto pasa, se verifica la cadena
   completa (`v3/snToken`, `v8/active`, `getSlbInfo`, `getLiveData`, stream)
   de inmediato y se detiene si funciona. Si falla, sigue con el siguiente.
4. Peticiones en serie con espera de 1.2 s entre sondas y 2 s en la cadena
   completa; se respeta `Retry-After` en HTTP 429 y se reintenta ante fallos
   pasajeros (`portal100024`, red, 5xx) cambiando de host.
5. Si nada verifica, se reverifica el perfil vigente sin repetir pruebas ya
   hechas en la misma ejecución.

Estado de líneas base: `state.json`, sección `mihogar` (huella de
`ultima.apk`) y `market` (md5 por paquete). El script registra la primera
versión vista sin descargar nada; descarga solo al detectar cambio.

La clave runtime del framework (`fc.b`) se instala desde la constante UUID
`k2.b.g()` del dex (`213f24ac-…` en Mi Hogar 4.35.1): sun-decodificarla da
la clave del portal, y el extractor la recoge escaneando UUIDs del pool.
Si el portal retira una clave para registro (`portal200001`) pero el perfil
vigente sigue verificando, el script lo reverifica y no publica cambios.

### Manual

```bash
pip install -r requirements.txt

# Verificar el perfil vigente (local o publicado)
python scripts/verificar_perfil.py --profile profile.json
python scripts/verificar_perfil.py --url https://akiro9982.github.io/xuper-profile/profile.json
# Detalle de cada comprobación (cabeceras del portal, XuperConfig, Pages)
python scripts/verificar_perfil.py --profile profile.json --verbose

# Probar una APK nueva sin publicar nada
python scripts/actualizar_perfil.py --apk C:\ruta\nueva.apk --dry-run

# Igual pero escribiendo profile.json verificado
python scripts/actualizar_perfil.py --apk C:\ruta\nueva.apk

# Con fuente market (atajo legacy)
python scripts/actualizar_perfil.py --source market --force-download

# Con modo auto: prueba Mi Hogar primero; si no hay material nuevo, usa market
python scripts/actualizar_perfil.py --source auto --fallback-market

# Con fuente mihogar (por defecto)
python scripts/actualizar_perfil.py --source mihogar --fallback-market
```

## Aviso de cambios del plugin público

Script `scripts/avisar_plugin.py` detecta si el repo público del plugin kino-plugin-xuper tiene cambios respecto a la línea base guardada.

- **Para qué sirve**: avisar cuándo cambian los datos del portal (hosts, build, clave, portalCode, sal, cabeceras) en el repositorio oficial, sin necesidad de copiar código.

- **Cómo correr**:
  `python scripts/avisar_plugin.py`

- **Primera corrida**: guarda la línea base en `.plugin_baseline.json` y sale 0, sin avisar.
- **Sin cambios**: sale 0 con mensaje "no hay cambios respecto a la línea base".
- **Con cambios**: sale 1 e informa qué cambió (hosts, clave, build, portalCode, sal, versión).
- **Sin datos del portal**: si el repo no publica datos del portal, sale 0 con "sin datos del portal en el repo, no conclusivo".

- **Línea base**: se guarda en `.plugin_baseline.json` en la raíz del proyecto. Puede sobrescribirse con la variable de entorno `PLUGIN_BASELINE_PATH`.

- **Salidas esperadas**:
  - `0`: sin cambios o primera corrida (línea base guardada).
  - `1`: detectaron cambios en los datos del portal.
  - `0`: no hay datos del portal en el repo.

```bash
python scripts/avisar_plugin.py
```

## Límites honestos

- Un APK oficial empaquetado (secneo/Jiagu) o con `PORTAL_KEY` vacío **no**
  aporta candidatos estáticos: el sistema lo detecta, no publica nada y lo
  informa en consola. Ese caso sigue siendo el «caso B» de la skill
  xuper-cleanup (emulador/Frida).
- Cambios de *forma* del protocolo (endpoints, cuerpos) exigen cambio de
  código en Xuper-KMP, no de perfil.
- La clave viaja en este repo público igual que en cada APK; publicar el
  perfil no añade exposición nueva.

## Tests

```bash
pip install pytest
python -m pytest tests -q
```

Los vectores de cripto son los ground-truth de `CryptoTest.kt` (Xuper-KMP).
