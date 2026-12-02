# acoes/transcricao.py
import re
import time
import asyncio
import difflib
import unicodedata

import speech_recognition as sr
from google import genai
from google.genai import types

import estado
from config import GEMINI_API_KEY, carregar_programas   # troque se o rodízio usa outro nome

MODELO_STT = "gemini-3.5-transcribe-live"
TIMEOUT_TOTAL = 12.0      # segundos; passou disso, cai no Google
COMANDOS = ["Oswaldo", "print", "câmera", "colar", "abrir", "fechar", "tocar", "ouvir",
            "status", "traduzir", "me lembra", "previsão", "Spotify"]


# ======================= Nomes de contatos =======================
def _norm(s):
    s = unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", s).strip()


def _fonetica(s):
    s = _norm(s).replace(" ", "")
    for a, b in [("ph", "f"), ("th", "t"), ("ct", "t"), ("ck", "k"),
                 ("w", "v"), ("y", "i"), ("h", ""), ("k", "c")]:
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s)


def buscar_contato(nome, contatos, corte=0.8):
    alvo = _norm(nome)
    if alvo in contatos:
        return contatos[alvo]
    if len(alvo) < 3:
        return None
    pontos = []
    for c, uid in contatos.items():
        r = max(difflib.SequenceMatcher(None, alvo, _norm(c)).ratio(),
                difflib.SequenceMatcher(None, _fonetica(alvo), _fonetica(c)).ratio())
        pontos.append((r, uid))
    pontos.sort(reverse=True)
    if pontos and pontos[0][0] >= corte and (len(pontos) == 1 or pontos[0][0] - pontos[1][0] > 0.1):
        return pontos[0][1]
    return None


# ======================= Gemini live =======================
def _vocabulario():
    try:
        programas = list(carregar_programas().keys())
    except Exception:
        programas = []
    return (list(estado.CONTATOS.keys()) + programas + COMANDOS)[:100]


async def _gemini_live(pcm_bytes, vocabulario):
    client = genai.Client(api_key=GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    config = types.LiveConnectConfig(
        response_modalities=["TEXT"],
        input_audio_transcription=types.AudioTranscriptionConfig(
            language_codes=["pt-BR", "en-US"],
            custom_vocabulary=vocabulario,
        ),
    )
    finais = []
    async with client.aio.live.connect(model=MODELO_STT, config=config) as sessao:
        passo = 3200  # 100 ms de áudio (16 kHz, 16 bits)
        for i in range(0, len(pcm_bytes), passo):
            await sessao.send_realtime_input(
                audio=types.Blob(data=pcm_bytes[i:i + passo], mime_type="audio/pcm;rate=16000"))
        await sessao.send_realtime_input(audio_stream_end=True)

        it = sessao.receive().__aiter__()
        while True:
            try:
                resp = await asyncio.wait_for(it.__anext__(), timeout=1.0 if finais else 6.0)
            except (asyncio.TimeoutError, StopAsyncIteration):
                break
            sc = resp.server_content
            if sc and sc.input_transcription and sc.input_transcription.text:
                finais.append(sc.input_transcription.text)
    return " ".join(finais).strip()


async def _com_timeout(pcm_bytes, vocabulario):
    return await asyncio.wait_for(_gemini_live(pcm_bytes, vocabulario), TIMEOUT_TOTAL)


# ======================= Fallback (Google) =======================
def _google(gravacao, taxa):
    audio = sr.AudioData(gravacao.tobytes(), taxa, 2)
    return sr.Recognizer().recognize_google(audio, language="pt-BR").strip()


#define o que pode ser um comando para musica ou abrir um programa, para que o Gemini seja chamado e não o Google
_PEDIDO_MUSICA = re.compile(r'\b(?:ouvir|tocar|toca|ouve|toque)\b', re.IGNORECASE)
_PEDIDO_ABRIR = re.compile(r'\babr(?:ir|a|e)\b', re.IGNORECASE)

# Define o que pode ser pedido de música ou abertura de programa
_PEDIDO_MUSICA = re.compile(r'\b(?:ouvir|tocar|toca|ouve|toque)\b', re.IGNORECASE)
_PEDIDO_ABRIR = re.compile(r'\babr(?:ir|a|e)\b', re.IGNORECASE)


def _revisar_gemini(gravacao, vocabulario, padrao_valido, tipo, texto_google):
    inicio = time.time()
    try:
        melhor = asyncio.run(_com_timeout(gravacao.tobytes(), vocabulario))
        if melhor and padrao_valido.search(melhor.strip()):
            print(f"    -> [STT] {tipo} via gemini-live ({time.time() - inicio:.1f}s) | google: '{texto_google}'")
            return melhor
        motivo = f"resposta fora do esperado: '{melhor}'" if melhor else "resposta vazia"
    except asyncio.TimeoutError:
        motivo = f"sem resposta em {TIMEOUT_TOTAL:.0f}s"
    except Exception as e:
        motivo = f"{type(e).__name__}: {str(e)[:120]}"

    print(f"    -> [STT] FALLBACK ({tipo}): mantendo texto do Google ({motivo})")
    return texto_google


def transcrever(gravacao, taxa=16000):
    # Google primeiro (rápido). Se não entender, levanta UnknownValueError e o voz.py trata.
    texto = _google(gravacao, taxa)
    texto_limpo = texto.strip()

    if _PEDIDO_MUSICA.search(texto_limpo):
        return _revisar_gemini(
            gravacao,
            ["Oswaldo", "tocar", "ouvir", "Spotify"],
            _PEDIDO_MUSICA,
            "música",
            texto,
        )

    if _PEDIDO_ABRIR.search(texto_limpo):
        try:
            programas = list(carregar_programas().keys())
        except Exception:
            programas = []

        if programas:
            vocabulario = (["abrir", "abra"] + programas)[:100]
            return _revisar_gemini(
                gravacao,
                vocabulario,
                _PEDIDO_ABRIR,
                "programa",
                texto,
            )

    return texto