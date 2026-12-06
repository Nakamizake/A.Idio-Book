"""Qual e a saida de audio padrao do sistema AGORA.

Existe por um motivo so: o PortAudio decide o "padrao" uma vez, no
`Pa_Initialize`, e guarda o INDICE do dispositivo. Trocar o fone pelo alto-falante
no Windows nao muda nada pra ele ate o app fechar — e o stream persistente do
player (um so, de proposito, ver `engine`) ficava tocando no dispositivo antigo.

Aqui so se PERGUNTA. Quem reage e o `DispositivoSounddevice`: comparando o
identificador de agora com o da ultima inicializacao, ele sabe quando reabrir.

No Windows a resposta vem do Core Audio (`IMMDeviceEnumerator`) por `ctypes`,
sem dependencia nova. Fora do Windows `id_da_saida_padrao()` devolve `None`, e
`None` quer dizer "nao sei": quem chama nao faz nada (a restricao no 5 do
projeto — o core roda em qualquer SO, isto so acrescenta onde sabe).
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

_CLSID_ENUMERADOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_ENUMERADOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_E_RENDER = 0  # saida (o contrario seria captura)
_E_CONSOLE = 0  # o papel que o painel de Som do Windows chama de "padrao"
_CLSCTX_ALL = 0x17
_COINIT_MULTITHREADED = 0x0

# Posicoes na vtable (IUnknown ocupa 0..2).
_RELEASE = 2
_GET_DEFAULT_AUDIO_ENDPOINT = 4  # IMMDeviceEnumerator
_GET_ID = 5  # IMMDevice


def id_da_saida_padrao() -> str | None:
    """Identificador estavel da saida padrao (o mesmo enquanto ela nao trocar).

    `None` fora do Windows, sem dispositivo de saida, ou se o Core Audio
    falhar por qualquer motivo — nunca levanta. Custa ~1 ms; pode ser chamada
    de qualquer thread (inicializa e encerra o COM dela mesma).
    """
    if sys.platform != "win32":
        return None
    try:
        return _ler_no_windows()
    except Exception:  # noqa: BLE001 - "nao sei" nunca derruba o player
        log.debug("nao consegui ler a saida padrao do Windows", exc_info=True)
        return None


def _ler_no_windows() -> str | None:
    import ctypes
    from ctypes import POINTER, WINFUNCTYPE, byref, c_void_p, wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    ole32 = ctypes.OleDLL("ole32")

    def guid(texto: str) -> GUID:
        g = GUID()
        ole32.CLSIDFromString(ctypes.c_wchar_p(texto), byref(g))
        return g

    def metodo(objeto: c_void_p, indice: int, restype: object, *argtypes: object) -> object:
        vtable = ctypes.cast(objeto, POINTER(POINTER(c_void_p))).contents
        return WINFUNCTYPE(restype, c_void_p, *argtypes)(vtable[indice])

    def soltar(objeto: c_void_p) -> None:
        if objeto:
            metodo(objeto, _RELEASE, wintypes.ULONG)(objeto)

    # S_OK ou S_FALSE: este chamador abriu o COM e tem que fechar. Se a thread
    # ja estava em outro modo (RPC_E_CHANGED_MODE), o COM ja existe e serve.
    try:
        ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
        abriu = True
    except OSError:
        abriu = False

    enumerador = c_void_p()
    dispositivo = c_void_p()
    texto = ctypes.c_wchar_p()
    try:
        ole32.CoCreateInstance(
            byref(guid(_CLSID_ENUMERADOR)), None, _CLSCTX_ALL,
            byref(guid(_IID_ENUMERADOR)), byref(enumerador),
        )
        try:
            metodo(enumerador, _GET_DEFAULT_AUDIO_ENDPOINT, ctypes.HRESULT,
                   ctypes.c_int, ctypes.c_int, POINTER(c_void_p))(
                enumerador, _E_RENDER, _E_CONSOLE, byref(dispositivo))
        except OSError:
            return None  # nenhuma saida ligada (E_NOTFOUND)
        metodo(dispositivo, _GET_ID, ctypes.HRESULT, POINTER(ctypes.c_wchar_p))(
            dispositivo, byref(texto))
        return texto.value
    finally:
        if texto:
            ole32.CoTaskMemFree(texto)
        soltar(dispositivo)
        soltar(enumerador)
        if abriu:
            ole32.CoUninitialize()
