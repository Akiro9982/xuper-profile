# xuper-profile

Perfil de conexión Xuper (build + clave vigentes), publicado en
<https://akiro9982.github.io/xuper-profile/profile.json>. Las apps lo descargan
al arrancar y ante un `portal200001`, y solo adoptan combinaciones que el
portal acepta.

## Automatización local (Windows)

La actualización corre en el PC, no en GitHub Actions: el runner de GitHub
queda bloqueado por región (`portal100024`). Los workflows programados se
retiraron.

- **`actualizar_local.py`**: ejecuta
  `scripts/actualizar_perfil.py --source mihogar --fallback-market` y muestra
  un resumen corto. Si `profile.json` cambió y quedó verificado, hace commit y
  push a `main`. Si no cambió nada, no hace commit.
- **`actualizar_local.bat`**: doble clic para ejecutarlo; sirve para el
  Programador de tareas de Windows.

Códigos de salida del script base: `0` verificado o sin cambios, `1` fallo
determinista, `2` APK sin material nuevo, `3` fallo pasajero (se reintenta).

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

# Probar una APK nueva sin publicar nada
python scripts/actualizar_perfil.py --apk C:\ruta\nueva.apk --dry-run

# Igual pero escribiendo profile.json verificado
python scripts/actualizar_perfil.py --apk C:\ruta\nueva.apk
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
