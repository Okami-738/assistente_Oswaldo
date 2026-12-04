import os
import io
import time
import zipfile
import tempfile
import threading
import subprocess
import asyncio
import requests

from config import MEU_USUARIO_ID, WEBHOOK_CHAT, PASTA_ATUAL
import estado
from discord_bot import enviar_pv, registrar_resposta_contato, obter_origem_canal


def acao_capturar_telas(tela=None):
    import mss
    import mss.tools

    imagens = []
    with mss.mss() as sct:
        telas = sct.monitors[1:] if len(sct.monitors) > 1 else sct.monitors

        # Inverte a tela 1 com a tela 2
        if len(telas) >= 2:
            telas[0], telas[1] = telas[1], telas[0]

        if tela is not None:
            if tela < 1 or tela > len(telas):
                raise ValueError(f"Tela {tela} não existe (disponíveis: 1 a {len(telas)}).")
            alvo = [telas[tela - 1]]
        else:
            alvo = list(telas)

        for idx, monitor in enumerate(alvo, start=1):
            captura = sct.grab(monitor)
            png_bytes = mss.tools.to_png(captura.rgb, captura.size)
            nome_arquivo = "print.png" if len(alvo) == 1 else f"print_{idx}.png"
            imagens.append((nome_arquivo, png_bytes))
    return imagens


def enviar_print_webhook(url_webhook, tela=None):
    try:
        imagens = acao_capturar_telas(tela=tela)
        files = {
            f"file{i}": (nome, dados, "image/png")
            for i, (nome, dados) in enumerate(imagens)
        }
        payload = {"content": f"🖥️ **Captura por voz ({len(imagens)} tela(s)):**"}
        requests.post(url_webhook, data=payload, files=files)
        print(f"[Webhook] Print de {len(imagens)} tela(s) enviada.")
    except Exception as e:
        print(f"[ERRO Print Voz]: {e}")


async def enviar_print_usuario(user_id, tela=None, canal_feedback=None):
    import discord

    try:
        if user_id != MEU_USUARIO_ID and tela is None:
            tela = 1

        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        imagens = acao_capturar_telas(tela=tela)
        estado.guardar_resultado("tirar_print", "imagens", imagens)
        arquivos = [
            discord.File(fp=io.BytesIO(dados), filename=nome)
            for nome, dados in imagens
        ]
        cabecalho = "🖥️ **Captura de tela:**" if user_id == MEU_USUARIO_ID else "**print do okami:**"
        await usuario.send(content=cabecalho, files=arquivos)
        await asyncio.to_thread(
            registrar_resposta_contato,
            user_id,
            "DM",
            cabecalho,
            [nome for nome, _ in imagens],
        )

        detalhe_tela = f" (tela {tela})" if tela else ""
        print(f"[DM Print] Enviada{detalhe_tela} para {usuario.name} ({user_id}).")

        if user_id != MEU_USUARIO_ID:
            msg_ok = f"✅ Print{detalhe_tela} enviada na DM de **{usuario.name}**."
            if canal_feedback:
                await canal_feedback.send(msg_ok)
            else:
                enviar_pv(msg_ok)

    except discord.Forbidden:
        msg_erro = "❌ Não consegui mandar DM (a pessoa bloqueou DMs ou não divide nenhum servidor com o bot)."
        print(f"[ERRO DM]: {msg_erro}")
        if canal_feedback:
            await canal_feedback.send(msg_erro)
        else:
            enviar_pv(msg_erro)
    except Exception as e:
        msg_erro = f"⚠️ Erro ao capturar/enviar print: `{e}`"
        print(f"[ERRO DM Print]: {e}")
        if canal_feedback:
            await canal_feedback.send(msg_erro)
        else:
            enviar_pv(msg_erro)


def acao_capturar_webcam():
    import cv2

    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        raise RuntimeError("Não foi possível acessar a webcam (pode estar em uso ou desconectada).")

    try:
        frame = None
        for _ in range(10):
            ret, temp = cap.read()
            if ret:
                frame = temp
            time.sleep(0.05)

        if frame is None:
            raise RuntimeError("A webcam abriu, mas não retornou imagem.")

        sucesso, buffer = cv2.imencode(".jpg", frame)
        if not sucesso:
            raise RuntimeError("Falha ao codificar a foto da webcam.")

        return buffer.tobytes()
    finally:
        cap.release()

async def solicitar_foto_autorizada(user_id, canal, nome_exibicao, username):
    """Fluxo único de autorização: o dono vê a foto e responde s/n na DM dele."""
    import discord

    if estado.CAMERA_LOCK is None:
        estado.CAMERA_LOCK = asyncio.Lock()

    async with estado.CAMERA_LOCK:
        foto_bytes = await asyncio.to_thread(acao_capturar_webcam)

        nome_agenda = next(
            (nome.capitalize() for nome, uid in estado.CONTATOS.items() if uid == user_id),
            nome_exibicao
        )

        aviso_contato = await canal.send("⏳ Aguardando autorização...")

        eu = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
        dm_dono = eu.dm_channel or await eu.create_dm()

        arquivo_dono = discord.File(fp=io.BytesIO(foto_bytes), filename="webcam.jpg")
        await dm_dono.send(
            content=(
                f"📷 **{nome_agenda}** (`{username}`) pediu uma foto da câmera.\n"
                f"Posso mandar para essa pessoa? Responda **`s`** ou **`n`** *(expira em 60s)*:"
            ),
            file=arquivo_dono
        )

        def check_resposta(m):
            return (
                m.author.id == MEU_USUARIO_ID
                and m.channel.id == dm_dono.id
                and m.content.strip().lower() in ("s", "n")
            )

        try:
            resposta = await estado.BOT_CLIENT.wait_for("message", check=check_resposta, timeout=60.0)
            decisao = resposta.content.strip().lower()
            origem = obter_origem_canal(canal)

            if decisao == "s":
                arquivo_contato = discord.File(fp=io.BytesIO(foto_bytes), filename="webcam.jpg")
                await canal.send(content="📷 **Foto da webcam:**", file=arquivo_contato)
                await aviso_contato.delete()
                await dm_dono.send(f"✅ Foto enviada para **{nome_agenda}**.")
                await asyncio.to_thread(
                    registrar_resposta_contato, user_id, origem,
                    "📷 **Foto da webcam:**", ["webcam.jpg"],
                )
            else:
                msg_recusa = "🚫 Pedido de câmera recusado."
                await aviso_contato.edit(content=msg_recusa)
                await dm_dono.send(f"❌ Envio recusado para **{nome_agenda}**.")
                await asyncio.to_thread(
                    registrar_resposta_contato, user_id, origem, msg_recusa,
                )

        except asyncio.TimeoutError:
            msg_timeout = "⌛ Tempo esgotado (sem resposta)."
            await aviso_contato.edit(content=msg_timeout)
            await dm_dono.send(f"⌛ Tempo esgotado para o pedido de **{nome_agenda}** (foto não enviada).")
            await asyncio.to_thread(
                registrar_resposta_contato, user_id, obter_origem_canal(canal), msg_timeout,
            )


async def solicitar_foto_autorizada_dm(user_id):
    """Entrada para a ferramenta da IA: pede autorização do dono e responde na DM do contato."""
    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        if not estado.CAMERA_ATIVA:
            await usuario.send("🚫 A câmera está desativada no momento.")
            return
        canal = usuario.dm_channel or await usuario.create_dm()
        await solicitar_foto_autorizada(user_id, canal, usuario.display_name, usuario.name)
    except Exception as e:
        enviar_pv(f"⚠️ Erro no pedido de foto (IA): `{e}`")


async def processar_comando_camera(message):
    import discord

    try:
        if message.author.id == MEU_USUARIO_ID:
            foto_bytes = await asyncio.to_thread(acao_capturar_webcam)
            arquivo = discord.File(fp=io.BytesIO(foto_bytes), filename="webcam.jpg")
            await message.channel.send(content="📷 **Foto da webcam:**", file=arquivo)
            return

        await solicitar_foto_autorizada(
            message.author.id,
            message.channel,
            message.author.display_name,
            message.author.name,
        )

    except Exception as e:
        msg_erro = f"⚠️ Erro ao capturar webcam: `{e}`"
        await message.channel.send(msg_erro)
        if message.author.id != MEU_USUARIO_ID:
            await asyncio.to_thread(
                registrar_resposta_contato,
                message.author.id,
                obter_origem_canal(message.channel),
                msg_erro,
            )

async def enviar_camera_usuario(user_id):
    import discord

    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        foto_bytes = await asyncio.to_thread(acao_capturar_webcam)
        arquivo = discord.File(fp=io.BytesIO(foto_bytes), filename="webcam.jpg")

        cabecalho = "📷 **Foto da webcam:**" if user_id == MEU_USUARIO_ID else "**foto do okami:**"
        await usuario.send(content=cabecalho, file=arquivo)
        await asyncio.to_thread(
            registrar_resposta_contato,
            user_id,
            "DM",
            cabecalho,
            ["webcam.jpg"],
        )

        print(f"[DM Câmera] Enviada para {usuario.name} ({user_id}).")

        if user_id != MEU_USUARIO_ID:
            eu = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
            arquivo_copia = discord.File(fp=io.BytesIO(foto_bytes), filename="webcam.jpg")
            await eu.send(
                content=f"✅ Foto da webcam enviada na DM de **{usuario.name}**:",
                file=arquivo_copia
            )

    except discord.Forbidden:
        enviar_pv("❌ Não consegui mandar DM (a pessoa bloqueou DMs ou não divide nenhum servidor com o bot).")
    except Exception as e:
        enviar_pv(f"⚠️ Erro ao capturar/enviar webcam: `{e}`")


def acao_ler_clipboard():
    from PIL import ImageGrab, Image
    import tkinter as tk

    conteudo = ImageGrab.grabclipboard()

    if isinstance(conteudo, Image.Image):
        buf = io.BytesIO()
        conteudo.save(buf, format="PNG")
        return "imagem", buf.getvalue()

    if isinstance(conteudo, list) and conteudo:
        caminhos_validos = [p for p in conteudo if os.path.isfile(p)]
        if caminhos_validos:
            return "arquivos", caminhos_validos

    root = tk.Tk()
    root.withdraw()
    try:
        texto = root.clipboard_get()
        if texto and texto.strip():
            return "texto", texto
    except tk.TclError:
        pass
    finally:
        root.destroy()

    return None, None


async def enviar_clipboard_usuario(user_id):
    import discord

    try:
        tipo, dados = await asyncio.to_thread(acao_ler_clipboard)

        if not tipo:
            enviar_pv("⚠️ A área de transferência está vazia ou contém um formato não suportado.")
            return

        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        eh_proprio = (user_id == MEU_USUARIO_ID)

        if tipo == "texto":
            cabecalho = "📋 **Área de transferência:**\n" if eh_proprio else "**colado do okami:**\n"
            if len(cabecalho) + len(dados) <= 2000:
                conteudo_enviado = f"{cabecalho}{dados}"
                await usuario.send(content=conteudo_enviado)
                await asyncio.to_thread(registrar_resposta_contato, user_id, "DM", conteudo_enviado)
                if not eh_proprio:
                    enviar_pv(f"✅enviado na DM de **{usuario.name}**:\n> {dados}")
            else:
                arquivo = discord.File(fp=io.BytesIO(dados.encode("utf-8")), filename="texto_colado.txt")
                await usuario.send(content=cabecalho.strip(), file=arquivo)
                await asyncio.to_thread(
                    registrar_resposta_contato,
                    user_id,
                    "DM",
                    cabecalho.strip(),
                    ["texto_colado.txt"],
                )
                if not eh_proprio:
                    eu = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
                    copia = discord.File(fp=io.BytesIO(dados.encode("utf-8")), filename="texto_colado.txt")
                    await eu.send(content=f"✅enviado na DM de **{usuario.name}**:", file=copia)

        elif tipo == "imagem":
            cabecalho = "📋 **Imagem da área de transferência:**" if eh_proprio else "**imagem do okami:**"
            arquivo = discord.File(fp=io.BytesIO(dados), filename="clipboard.png")
            await usuario.send(content=cabecalho, file=arquivo)
            await asyncio.to_thread(
                registrar_resposta_contato,
                user_id,
                "DM",
                cabecalho,
                ["clipboard.png"],
            )

            if not eh_proprio:
                eu = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
                copia = discord.File(fp=io.BytesIO(dados), filename="clipboard.png")
                await eu.send(content=f"✅ Imagem enviada na DM de **{usuario.name}**:", file=copia)

        elif tipo == "arquivos":
            cabecalho = f"📋 **Arquivo(s) colado(s) ({len(dados)}):**" if eh_proprio else "**arquivo(s) do okami:**"
            arquivos_dest = [discord.File(p) for p in dados[:10]]
            await usuario.send(content=cabecalho, files=arquivos_dest)
            await asyncio.to_thread(
                registrar_resposta_contato,
                user_id,
                "DM",
                cabecalho,
                [os.path.basename(p) for p in dados[:10]],
            )

            if not eh_proprio:
                eu = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
                arquivos_copia = [discord.File(p) for p in dados[:10]]
                await eu.send(content=f"✅ Arquivo enviado na DM de **{usuario.name}**:", files=arquivos_copia)

        print(f"[DM Colar] ({tipo}) Enviado para {usuario.name} ({user_id}).")

    except discord.HTTPException as e:
        enviar_pv(f"⚠️ Erro do Discord ao enviar (arquivo muito pesado?): `{e}`")
    except discord.Forbidden:
        enviar_pv("❌ Não consegui mandar DM (a pessoa bloqueou DMs ou não divide nenhum servidor com o bot).")
    except Exception as e:
        enviar_pv(f"⚠️ Erro ao colar conteúdo: `{e}`")

async def enviar_resultado_usuario(user_id, chave):
    import discord

    item = estado.pegar_resultado(chave)
    if not item:
        enviar_pv("⚠️ Esse resultado expirou antes de eu enviar. Gere de novo e peça outra vez.")
        return

    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        eh_proprio = (user_id == MEU_USUARIO_ID)

        if item["tipo"] == "texto":
            cabecalho = "" if eh_proprio else "**do okami:**\n"
            texto = item["dados"]
            if len(cabecalho) + len(texto) <= 2000:
                enviado, anexos = f"{cabecalho}{texto}", None
                await usuario.send(content=enviado)
            else:
                arquivo = discord.File(fp=io.BytesIO(texto.encode("utf-8")), filename="resultado.txt")
                enviado, anexos = cabecalho.strip() or "📄", ["resultado.txt"]
                await usuario.send(content=enviado, file=arquivo)
            descricao = "o texto"
        else:
            imagens = item["dados"]
            if not eh_proprio:
                imagens = imagens[:1]   # contato só recebe a tela 1, igual ao enviar_print_usuario
            arquivos = [discord.File(fp=io.BytesIO(d), filename=n) for n, d in imagens]
            enviado = "🖥️ **Captura de tela:**" if eh_proprio else "**print do okami:**"
            await usuario.send(content=enviado, files=arquivos)
            anexos = [n for n, _ in imagens]
            descricao = "o print"

        await asyncio.to_thread(registrar_resposta_contato, user_id, "DM", enviado, anexos)
        if not eh_proprio:
            enviar_pv(f"✅ Enviei {descricao} na DM de **{usuario.name}**.")

    except discord.Forbidden:
        enviar_pv("❌ Não consegui mandar DM (a pessoa bloqueou DMs ou não divide nenhum servidor com o bot).")
    except Exception as e:
        print(f"[ERRO DM Resultado]: {e}")
        enviar_pv(f"⚠️ Erro ao enviar o resultado: `{e}`")

def acao_copiar_oswaldo():
    try:
        zip_path = os.path.join(tempfile.gettempdir(), "oswaldo_org.zip")
        if os.path.exists(zip_path):
            os.remove(zip_path)

        ignorados = {".git", "__pycache__", ".venv", "venv"}
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for raiz, dirs, arquivos in os.walk(PASTA_ATUAL):
                dirs[:] = [d for d in dirs if d not in ignorados]
                for arquivo in arquivos:
                    if arquivo.endswith((".pyc", ".pyo")):
                        continue
                    caminho_completo = os.path.join(raiz, arquivo)
                    caminho_relativo = os.path.relpath(caminho_completo, PASTA_ATUAL)
                    zf.write(caminho_completo, caminho_relativo)

        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f'Set-Clipboard -Path "{zip_path}"'],
            creationflags=0x08000000,
            check=True
        )

        def _remover_temp():
            try:
                if os.path.exists(zip_path):
                    os.remove(zip_path)
            except Exception:
                pass

        threading.Timer(60.0, _remover_temp).start()
        return "📦 **Pasta `oswaldo_org` compactada e copiada para a área de transferência!**"
    except Exception as e:
        return f"⚠️ Erro ao copiar Oswaldo: `{e}`"


def _para_jpeg(img, largura_max=1600):
    from PIL import Image
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.width > largura_max:
        img = img.resize((largura_max, int(img.height * largura_max / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def acao_olhar_tela(pergunta="O que está na tela?", origem="tela", monitor=1):
    from PIL import Image
    from acoes.cerebro import descrever_imagem_gemini
    from acoes.ia_utils import descrever_imagem_local

    try:
        jpeg = None
        texto_extra = ""

        if origem == "clipboard":
            tipo, dados = acao_ler_clipboard()
            if tipo == "imagem":
                jpeg = _para_jpeg(Image.open(io.BytesIO(dados)))
            elif tipo == "arquivos":
                for caminho in dados:
                    try:
                        jpeg = _para_jpeg(Image.open(caminho))
                        break
                    except Exception:
                        continue
                if jpeg is None:
                    return "⚠️ Os arquivos copiados não são imagens."
            elif tipo == "texto":
                texto_extra = f"\n\nTexto copiado pelo usuário:\n{dados[:6000]}"
            else:
                return "⚠️ A área de transferência está vazia."
        else:
            try:
                imagens = acao_capturar_telas(int(monitor))   # mesma numeração do !print
            except ValueError as e:
                return f"⚠️ {e}"
            jpeg = _para_jpeg(Image.open(io.BytesIO(imagens[0][1])))

        prompt = (
            "Analise o conteúdo capturado do computador do Okami e responda ao pedido abaixo. "
            "Transcreva fielmente mensagens de erro, trechos de código e textos relevantes; "
            "não invente o que não estiver legível. Responda em português, direto, "
            "com no máximo uns 1500 caracteres.\n\n"
            f"Pedido: {pergunta}{texto_extra}"
        )
        sistema = (
            "Você é Oswaldo, assistente do Okami/Gustavo. Analisa telas e imagens com precisão técnica, "
            "em português brasileiro, sem enrolação. Mantenha só um toque curto de simpatia."
        )

        texto, modelo = descrever_imagem_gemini(jpeg, prompt, max_tokens=1500, prompt_sistema=sistema)
        if texto:
            print(f"[Olhar tela] analisado por {modelo}")
        elif jpeg is not None:
            print("[Olhar tela] FALLBACK: Gemini indisponível, usando modelo local")
            try:
                texto = descrever_imagem_local(jpeg, prompt=prompt)
            except Exception as e:
                print(f"[AVISO Visão local]: {e}")

        if not texto:
            return "⚠️ Não consegui analisar agora (modelos indisponíveis)."
        return texto if len(texto) <= 1900 else texto[:1900].rstrip() + "…"
    except Exception as e:
        return f"⚠️ Erro ao capturar/analisar a tela: `{e}`"
