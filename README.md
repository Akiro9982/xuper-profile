# xuper-profile

Perfil de conexión Xuper (build + clave vigentes), publicado en
<https://akiro9982.github.io/xuper-profile/profile.json>. Las apps lo descargan
al arrancar y ante un `portal200001`, y solo adoptan combinaciones que el
portal acepta.

## Automatización (workflows)

| Workflow | Qué hace |
|---|---|
| **Canario del perfil** (diario) | Verifica el `profile.json` publicado contra el portal real (registro → sesión → catálogo → stream, terminal desechable). Si ya no sirve, abre una Issue. |
| **Actualizar perfil** (cada 6 h / manual) | Sondea el updater propio de Mi Hogar (`https://mitvhogar.com/tvp/ultima.apk`, por ETag/longitud); al cambiar, descarga la APK al runner, extrae candidatos (clave/build), los verifica contra el portal y **solo publica** si la cadena completa responde. Si nada verifica, no toca el perfil y abre una Issue (`scripts/actualizar_perfil.py`). El sondeo del market genérico sigue disponible con `--source market`. |

Estado de líneas base: `state.json`, sección `mihogar` (huella de
`ultima.apk`) y `market` (md5 por paquete). El workflow registra la
primera versión vista sin descargar nada; descarga solo al detectar cambio.

La clave runtime del framework (`fc.b`) se instala desde la constante UUID
`k2.b.g()` del dex (`213f24ac-…` en Mi Hogar 4.35.1): sun-decodificarla da
la clave del portal, y el extractor la recoge escaneando UUIDs del pool.
Si el portal retira una clave para registro (`portal200001`) pero el perfil
vigente sigue verificando, el workflow lo reverifica y no publica cambios.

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
  aporta candidatos estáticos: el sistema lo detecta, no publica nada y deja
  Issue. Ese caso sigue siendo el «caso B» de la skill xuper-cleanup
  (emulador/Frida).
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
