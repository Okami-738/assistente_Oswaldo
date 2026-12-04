import base64
import asyncio
import requests
import numpy as np

#pro novo situacao
import io
import ollama
from config import MODELO_VISAO_LOCAL



from config import MEU_USUARIO_ID
import estado
from discord_bot import registrar_resposta_contato, obter_origem_canal
from acoes.captura import acao_capturar_webcam

MODELO_GEMINI_CACHE = None


import io
import ollama
from config import MODELO_VISAO_LOCAL

def descrever_imagem_local(imagem, prompt="me diga uma cor muito bonita"):
    """
    'imagem' pode ser:
    - str / Path (caminho do arquivo .png/.jpg)
    - bytes (imagem já codificada)
    - PIL.Image.Image (captura em memória)
    """
    if hasattr(imagem, "save"):  # Caso venha como objeto PIL.Image
        buffer = io.BytesIO()
        imagem.save(buffer, format="JPEG", quality=85)
        entrada_imagem = buffer.getvalue()
    else:
        entrada_imagem = imagem

    resposta = ollama.chat(
        model=MODELO_VISAO_LOCAL,
        messages=[
            {
                "role": "user",
                "content": prompt,
                "images": [entrada_imagem],
            }
        ],
        options={"temperature": 0.2},
        keep_alive=0,  # Descarrega o modelo da VRAM imediatamente após responder
    )
    return resposta["message"]["content"].strip()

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


def acao_descrever_situacao():
    if not MODELO_VISAO_LOCAL:
        return "⚠️ Modelo de visão local (`MODELO_VISAO_LOCAL`) não configurado."

    foto_bruta = acao_capturar_webcam()
    foto_leve = _preparar_imagem_leve(foto_bruta)

    prompt = (
        "Analise a imagem da webcam e responda em português em 2 ou 3 frases curtas, "
        "descrevendo apenas o que está claramente visível, sem inventar detalhes no escuro.\n"
        "Siga estritamente UMA das opções abaixo:\n"
        "- CASO 1 (Cadeira vazia / sem pessoa): Responda APENAS 'Não há ninguém na frente do PC no momento.' e pare.\n"
        "- CASO 2 (Há uma pessoa visível): Descreva o que ela está fazendo, sua postura, expressão e roupas, "
        "e mencione apenas objetos claramente iluminados ao fundo (não mencione cadeira vazia)."
    )

    from acoes.cerebro import descrever_imagem_gemini   # import tardio, evita circular

    texto, modelo = descrever_imagem_gemini(foto_leve, prompt)
    if texto:
        print(f"[Situação] descrito por {modelo}")
        return texto

    print("[Situação] FALLBACK: Gemini indisponível, usando modelo local")
    return descrever_imagem_local(foto_leve, prompt=prompt)


async def processar_comando_situacao(message):
    if estado.CAMERA_LOCK is None:
        estado.CAMERA_LOCK = asyncio.Lock()

    try:
        async with message.channel.typing():
            async with estado.CAMERA_LOCK:
                descricao = await asyncio.to_thread(acao_descrever_situacao)
        resposta = f"**Situação atual do endeota:** {descricao}"
        await message.channel.send(resposta)
        await asyncio.to_thread(
            registrar_resposta_contato,
            message.author.id,
            obter_origem_canal(message.channel),
            resposta,
        )
    except Exception as e:
        msg_erro = f"⚠️ Erro ao verificar situação: `{e}`"
        await message.channel.send(msg_erro)
        await asyncio.to_thread(
            registrar_resposta_contato,
            message.author.id,
            obter_origem_canal(message.channel),
            msg_erro,
        )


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