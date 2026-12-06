"""A.Idio Book — audiobook player offline com TTS local.

Direcao das dependencias (regra, nao estilo):

    library  ->  ingest  ->  tts  ->  player  ->  ui

`ingest` nao conhece `tts`; `tts` nao conhece `player`; `player` nao conhece
`ui`. E isso que permite testar modulo isolado e entregar o OCR como instalador
separado. Import "pra tras" significa que a modelagem esta errada.
"""

# FONTE UNICA da versao. O `installer.iss` tinha a dele ("1.0.0") e este arquivo
# dizia "0.1.0" — duas verdades sobre o que foi entregue, e nenhuma delas errava
# sozinha o bastante pra alguem notar. Desde 2026-10-03 o `build.ps1` le daqui e
# passa pro ISCC por `/DVersao`, e ha teste prendendo que os dois concordam.
#
# Subir a versao faz parte de entregar, nao e enfeite: e o numero que aparece em
# "Aplicativos instalados" e no nome do instalador que ele roda por cima.
__version__ = "1.5.1"
