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
from config import GEMINI_API_KEY, GEMINI_API_KEYS, carregar_programas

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


async def _gemini_live(pcm_bytes, vocabulario, chave=None, gap=1.0):
    client = genai.Client(api_key=chave or GEMINI_API_KEY, http_options={"api_version": "v1beta"})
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
                resp = await asyncio.wait_for(it.__anext__(), timeout=gap if finais else 6.0)
            except (asyncio.TimeoutError, StopAsyncIteration):
                break
            sc = resp.server_content
            if sc and sc.input_transcription and sc.input_transcription.text:
                finais.append(sc.input_transcription.text)
    return " ".join(finais).strip()


async def _com_timeout(pcm_bytes, vocabulario, timeout=TIMEOUT_TOTAL, chave=None, gap=1.0):
    return await asyncio.wait_for(_gemini_live(pcm_bytes, vocabulario, chave, gap), timeout)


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


def _revisar_gemini(gravacao, vocabulario, padrao_valido, tipo, texto_google, timeout=None, gap=1.0, min_ratio=0.0):
    inicio = time.time()
    limite = timeout or TIMEOUT_TOTAL
    chaves = [k for k in (GEMINI_API_KEYS or [GEMINI_API_KEY]) if k]
    motivo = "sem chave configurada"
    for n, chave in enumerate(chaves, 1):
        restante = limite - (time.time() - inicio)
        if restante < 3:
            break
        try:
            melhor = asyncio.run(_com_timeout(gravacao.tobytes(), vocabulario, restante, chave, gap))
            melhor = (melhor or "").strip()
            if melhor and padrao_valido.search(melhor):
                if len(melhor.split()) >= min_ratio * len(texto_google.split()):
                    print(f"    -> [STT] {tipo} via gemini-live, chave {n} ({time.time() - inicio:.1f}s) | google: '{texto_google}'")
                    return melhor
                motivo = f"resposta curta demais ({len(melhor.split())} palavras vs {len(texto_google.split())} do Google): '{melhor}'"
            else:
                motivo = f"resposta fora do esperado: '{melhor}'" if melhor else "resposta vazia"
            break                                   # outra chave daria o mesmo resultado
        except asyncio.TimeoutError:
            motivo = f"sem resposta em {limite:.0f}s"
            break                                   # o tempo acabou
        except Exception as e:
            motivo = f"{type(e).__name__}: {str(e)[:120]}"   # erro da chave/conexão: tenta a próxima chave

    print(f"    -> [STT] FALLBACK ({tipo}): mantendo texto do Google ({motivo})")
    return texto_google


# Frase de objetivo ("objetivo novo abra o roblox..."): é longa e cheia de nomes, então o Google sozinho erra/corta.
# Parar o objetivo é curto e precisa ser rápido, então não passa pelo Gemini.
_PEDIDO_OBJETIVO = re.compile(r'\bobjetivo\b', re.IGNORECASE)
_PARAR_OBJETIVO = re.compile(
    r'\b(?:para|pare|parar|cancela\w*|aborta\w*|interrompe\w*)\s+(?:o\s+|a\s+|esse\s+|essa\s+|este\s+|esta\s+)?(?:objetivo|tarefa)\b',
    re.IGNORECASE)


def transcrever(gravacao, taxa=16000):
    # Google primeiro (rápido). Se não entender, levanta UnknownValueError e o voz.py trata.
    texto = _google(gravacao, taxa)
    texto_limpo = texto.strip()

    if _PEDIDO_OBJETIVO.search(texto_limpo) and not _PARAR_OBJETIVO.search(texto_limpo):
        duracao = len(gravacao) / float(taxa)
        return _revisar_gemini(
            gravacao,
            _vocabulario(),
            _PEDIDO_OBJETIVO,
            "objetivo",
            texto,
            timeout=max(TIMEOUT_TOTAL, duracao * 1.3 + 6),   # a Live API transcreve em tempo real: áudio longo precisa de mais tempo
            gap=2.5,                                          # frases longas chegam em pedaços mais espaçados
            min_ratio=0.6,                                    # se o Gemini devolver bem menos que o Google, mantém o Google
        )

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