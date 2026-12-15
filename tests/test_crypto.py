"""Vectores ground-truth de CryptoTest.kt (Xuper-KMP): byte-exactos contra la app."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from portal_crypto import decrypt_response, derive_key, encrypt_request, sun_decode, sun_encode  # noqa: E402

PORTAL_KEY = "568e194f-d170-4369-96e8-4a457f641880"
EXPECTED_KEY_HEX = "e7af1ed7de1ffddd7bd3fe37ebdffde9ef3fe1ae39edfeb8"
V1_JSON = ('{"authCode":"","authVersion":"","channel":"default","macAddr":"02:00:00:00:00:00",'
           '"matadata":"","openNum":14,"reserve1":"583442714b345572434a4d5769637461545a735936413d3d",'
           '"signdata":"","snToken":"","loginType":"2","appLanguage":"es","apkVersion":"49902",'
           '"sysVersion":"2026-10-26 20:20:08_35_15_6.1.90-perf+","appId":"com.android.msandroid",'
           '"hardwareInfo":"Samsung","model":"SM-S908N","product":"b0qksx","cpu":"arm64-v8a",'
           '"B29":"","portalCode":"","deviceToken":"","sn":"4c3b596ade128c770e86d19424c6f38a",'
           '"drmId":"","sdkVer":35}')
V1_BODY_HEX = (
               "5952384c4d423138745962563979706646797146686839633568445468687271684670304b6438517357337a41515764374a"
               "61654174662f4538466e374271526961744c6e65465a662b38335844567670756435334742674a6b6e796766486576594867"
               "6d56444467764a765834327a7736426c3178414d4c2b755679514a4f51586979744b32666c786a566465673476686c575833"
               "4231577a6c307a745266776365465162794e386a72664274323977666661527164576145332b616a39496e37546b4948754e"
               "357978554d586147337842497a77384d514f726e6b44654e38744c4c787957304c4f317a7a5369416c69584a673945565343"
               "7077634e6e326c5245312b736e396b52546e4e4f69326e43325674356e6d38584c5147766750704663797863555556323943"
               "593241614368642f303633736c444c4253443657545a7358324a614e6341327177743165302f3537696a6648515271593343"
               "37453950395731735441726d61554979466739394c4a336b4f7235384857684e6f5973533672534754797744693346596968"
               "4d7674644c464b51465747324b6e506f59525875574e43374b4656614869674a5648777748556335756a476c6e5a6277302f"
               "61436b786c79502f45506c5366736f6e446f4931654a51494d7a6943312b5655675579345833366947756d494b6a59787634"
               "5742446958392f424e71664e6d364d4d556a4f437839794e396c3345626c5639784d785856455a4541706a39774d506b4f72"
               "75753153776f747332383576764d4a6473796c454642456a5762487566716f544b646f554a544c77535432525a7a30554c68"
               "716e576138475331564530715972567859397451594b5558373244412f62396b304542324c7a766347526544767851325956"
               "52734d6d7a5758745553316462374b414b70787079466146372b654c49565064694a732b6a765134514e5a64474954535036"
               "6a36466f"
)


def test_derive_key_runtime():
    assert derive_key(PORTAL_KEY).hex() == EXPECTED_KEY_HEX


def test_sun_roundtrip():
    data = bytes((i * 37 + 11) % 256 for i in range(257))
    assert sun_decode(sun_encode(data)) == data


def test_encrypt_matches_capture():
    assert encrypt_request(V1_JSON, PORTAL_KEY) == V1_BODY_HEX


def test_decrypt_inverts():
    assert decrypt_response(V1_BODY_HEX, PORTAL_KEY) == V1_JSON


def test_hex48_key_used_raw():
    assert derive_key(EXPECTED_KEY_HEX).hex() == EXPECTED_KEY_HEX
    assert decrypt_response(encrypt_request('{"a":1}', EXPECTED_KEY_HEX), EXPECTED_KEY_HEX) == '{"a":1}'
