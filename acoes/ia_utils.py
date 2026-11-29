import base64
import asyncio
import requests
import numpy as np

from config import GEMINI_API_KEY, MEU_USUARIO_ID
import estado
from acoes.captura import acao_capturar_webcam

MODELO_GEMINI_CACHE = None


def obter_previsao(amanha=False, user_id=MEU_USUARIO_ID, nome_usuario=""):
    info_local = estado.CIDADES_CONTATOS.get(user_id, estado.CIDADES_CONTATOS[MEU_USUARIO_ID])
    cidade = info_local["cidade"]
    lat = info_local["lat"]
    lon = info_local["lon"]

    idx = 1 if amanha else 0
    eh_dono = (user_id == MEU_USUARIO_ID)

    t_min = None
    t_max = None
    chuva = None

    # 1ª Tentativa: wttr.in
    try:
        cidade_url = cidade.split(",")[0].strip().replace(" ", "+")
        url_wttr = f"https://wttr.in/{cidade_url}?format=j1"
        resp = requests.get(url_wttr, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        dados = resp.json()["weather"][idx]

        t_min = float(dados["mintempC"])
        t_max = float(dados["maxtempC"])
        chuva = max(int(h["chanceofrain"]) for h in dados["hourly"])
    except Exception:
        # 2ª Tentativa (Backup): Open-Meteo
        try:
            url_om = (
                f"https://api.open-meteo.com/v1/forecast"
                f"?latitude={lat}&longitude={lon}"
                f"&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
                f"&timezone=America%2FSao_Paulo&forecast_days=2"
            )
            resp = requests.get(url_om, timeout=15)
            resp.raise_for_status()
            dados = resp.json()["daily"]

            t_min = dados["temperature_2m_min"][idx]
            t_max = dados["temperature_2m_max"][idx]
            chuva = dados["precipitation_probability_max"][idx]
        except Exception as e:
            return f"⚠️ Não consegui buscar a previsão do tempo no momento (`{e}`)."

    if eh_dono:
        return (
            f"📉`{t_min:.1f}°C`\n"
            f"📈`{t_max:.1f}°C`\n"
            f"☔`{chuva}%`"
        )

    apelido = nome_usuario.capitalize() if nome_usuario else "parceiro"
    return (
        f"oiee **{apelido}**, previsão de **{cidade}**\n"
        f"📉Minima **{t_min:.1f}°C** e 📈Máxima **{t_max:.1f}°C**\n"
        f"Chance de chuva: **{chuva}%**"
    )


def _preparar_imagem_leve(foto_bytes, largura_max=640, qualidade=80):
    import cv2
    arr = np.frombuffer(foto_bytes, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return foto_bytes

    altura, largura = img.shape[:2]
    if largura > largura_max:
        nova_altura = int(altura * (largura_max / largura))
        img = cv2.resize(img, (largura_max, nova_altura), interpolation=cv2.INTER_AREA)

    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), qualidade])
    return buf.tobytes() if ok else foto_bytes


def _listar_modelos_candidatos(headers):
    if MODELO_GEMINI_CACHE:
        return [MODELO_GEMINI_CACHE]

    resp = requests.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers=headers,
        timeout=15
    )
    if not resp.ok:
        try:
            detalhe = resp.json().get("error", {}).get("message", resp.text)
        except Exception:
            detalhe = resp.text
        raise RuntimeError(f"Erro ao listar modelos (HTTP {resp.status_code}): {detalhe}")

    modelos = resp.json().get("models", [])
    ignorados = (
        "embedding", "aqa", "imagen", "veo", "tts",
        "audio", "image", "live", "robotics", "computer-use", "customtools", "gemma"
    )

    validos = [
        m["name"] for m in modelos
        if "generateContent" in m.get("supportedGenerationMethods", [])
        and not any(tag in m.get("name", "").lower() for tag in ignorados)
    ]

    if not validos:
        raise RuntimeError("Nenhum modelo compatível com generateContent disponível.")

    def _prioridade(nome):
        n = nome.lower()
        if "hydrogen" in n:
            return 0
        if "flash-lite" in n:
            return 1
        if "flash" in n:
            return 2
        return 3

    return sorted(validos, key=_prioridade)


def acao_descrever_situacao():
    global MODELO_GEMINI_CACHE

    if not GEMINI_API_KEY or GEMINI_API_KEY == "...":
        return "⚠️ Chave da API do Gemini não configurada."

    foto_bruta = acao_capturar_webcam()
    foto_leve = _preparar_imagem_leve(foto_bruta)
    imagem_b64 = base64.b64encode(foto_leve).decode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY
    }
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {
                    "text": (
                        "Descreva brevemente em português (1 a 3 frases curtas e naturais) "
                        "o que a pessoa está fazendo ou qual é a situação dela na webcam agora. expressões, gestos, postura e roupas"
                        "o que está na cama no quarto no fundo da imagem, que objetos estão nela."
                        "Se a cadeira estiver vazia ou ninguém aparecer, apenas diga que não está na frente do PC no momento."
                    )
                },
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": imagem_b64
                    }
                }
            ]
        }]
    }

    candidatos = _listar_modelos_candidatos(headers)
    ultimo_erro = "Nenhum modelo respondeu."

    for modelo in candidatos:
        url = f"https://generativelanguage.googleapis.com/v1beta/{modelo}:generateContent"
        resp = requests.post(url, headers=headers, json=payload, timeout=45)

        if resp.ok:
            MODELO_GEMINI_CACHE = modelo
            print(f"[Gemini] Modelo em uso: {modelo}")
            dados = resp.json()
            partes = dados["candidates"][0]["content"]["parts"]
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
            return texto.strip()

        MODELO_GEMINI_CACHE = None
        try:
            detalhe = resp.json().get("error", {}).get("message", resp.text)
        except Exception:
            detalhe = resp.text
        ultimo_erro = f"{modelo} -> HTTP {resp.status_code}: {detalhe}"

        if resp.status_code in (401, 403, 429):
            break

    raise RuntimeError(ultimo_erro)


async def processar_comando_situacao(message):
    if estado.CAMERA_LOCK is None:
        estado.CAMERA_LOCK = asyncio.Lock()

    try:
        async with message.channel.typing():
            async with estado.CAMERA_LOCK:
                descricao = await asyncio.to_thread(acao_descrever_situacao)
        await message.channel.send(f"**Situação atual do endeota:** {descricao}")
    except Exception as e:
        await message.channel.send(f"⚠️ Erro ao verificar situação: `{e}`")


def acao_traduzir(texto=None):
    import tkinter as tk

    if not texto:
        root = tk.Tk()
        root.withdraw()
        try:
            texto = root.clipboard_get()
        except tk.TclError:
            texto = ""
        finally:
            root.destroy()

    texto = (texto or "").strip()
    if not texto:
        return "⚠️ Não há nenhum texto na área de transferência para traduzir."

    try:
        url = "https://translate.googleapis.com/translate_a/single"
        params = {
            "client": "gtx",
            "sl": "auto",
            "tl": "pt",
            "dt": "t",
            "q": texto,
        }
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        dados = resp.json()

        idioma_origem = dados[2] if len(dados) > 2 else "?"

        if idioma_origem == "pt":
            params["tl"] = "en"
            resp = requests.get(url, params=params, timeout=10)
            resp.raise_for_status()
            dados = resp.json()
            idioma_destino = "EN"
        else:
            idioma_destino = "PT"

        traducao = "".join(parte[0] for parte in dados[0] if parte[0])
        if len(traducao) > 1900:
            traducao = traducao[:1900] + "..."

        return f"🌐 **Tradução ({idioma_origem.upper()} → {idioma_destino}):**\n{traducao}"
    except Exception as e:
        return f"⚠️ Erro ao traduzir: `{e}`"