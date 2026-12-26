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


def _recortar_por_descricao(png, descricao):
    """PNG só com a parte descrita, ou None se a IA não encontrar."""
    from PIL import Image
    from acoes.cerebro import descrever_imagem_gemini

    img = Image.open(io.BytesIO(png)).convert("RGB")
    prompt = (
        f"Parte da tela que o usuário quer recortar: {descricao}\n\n"
        'Responda SOMENTE com JSON, sem markdown: {"box_2d": [ymin, xmin, ymax, xmax]}\n'
        "Coordenadas de 0 a 1000. A caixa deve cobrir a parte inteira. "
        'Se ela não estiver visível, responda {"box_2d": null}.'
    )
    texto, modelo = descrever_imagem_gemini(
        _para_jpeg(img, largura_max=1600), prompt, max_tokens=600,
        prompt_sistema="Você localiza regiões em capturas de tela. Nunca invente o que não está visível.",
        modelos=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
    )
    if not texto:
        raise RuntimeError("o Gemini está indisponível")
    try:
        y0, x0, y1, x1 = [max(0.0, min(1000.0, float(v))) for v in _extrair_json(texto)["box_2d"]]
    except (KeyError, TypeError, ValueError):
        return None

    W, H = img.size
    folga = 8   # pixels, para não cortar a borda
    caixa = (max(0, int(x0 * W / 1000) - folga), max(0, int(y0 * H / 1000) - folga),
             min(W, int(x1 * W / 1000) + folga), min(H, int(y1 * H / 1000) + folga))
    if x1 <= x0 or y1 <= y0:
        return None
    saida = io.BytesIO()
    img.crop(caixa).save(saida, format="PNG")
    print(f"[Recorte] '{descricao}' via {modelo}")
    return saida.getvalue()


def copiar_texto_clipboard(texto):
    """Coloca texto (UTF-8, com acentos) na área de transferência do Windows."""
    import base64
    b64 = base64.b64encode(texto.encode("utf-8")).decode()
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')))"],
        creationflags=0x08000000, check=True, timeout=15,
    )


def acao_copiar_da_tela(o_que, janela=None, tela=None):
    """Lê o que está escrito na tela (ou numa janela) e copia só a parte pedida para o clipboard."""
    from PIL import Image
    from acoes.cerebro import descrever_imagem_gemini

    o_que = (o_que or "").strip()
    if not o_que:
        return "⚠️ Diz o que eu devo copiar (ex.: 'o código de erro')."
    try:
        imagens = _capturar_para_print(tela, janela)
    except Exception as e:
        return f"⚠️ Não copiei: {e}."

    prompt = (
        f"Texto que o usuário quer copiar: {o_que}\n\n"
        "Copie EXATAMENTE como está escrito na imagem (mesmas letras, números, símbolos, maiúsculas e "
        "quebras de linha), sem corrigir, traduzir ou resumir. Copie só a parte pedida, sem explicação, "
        "sem aspas e sem markdown. Se essa parte não estiver visível na imagem, responda apenas: NAO_ENCONTRADO"
    )
    sistema = "Você faz OCR em capturas de tela de um PC Windows. Nunca invente texto que não está visível."
    ia_falhou = False
    for _, png in imagens[:2]:
        img = Image.open(io.BytesIO(png)).convert("RGB")
        texto, modelo = descrever_imagem_gemini(
            _para_jpeg(img, largura_max=2000), prompt, max_tokens=2000, prompt_sistema=sistema,
            modelos=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
        )
        if not texto:
            ia_falhou = True
            continue
        texto = texto.strip()
        if texto.startswith("```"):
            texto = texto.strip("`").split("\n", 1)[-1].strip()
        if not texto or "NAO_ENCONTRADO" in texto.upper():
            continue
        texto = texto[:8000]
        try:
            copiar_texto_clipboard(texto)
        except Exception as e:
            return f"⚠️ Li o texto, mas não consegui copiar: `{e}`"
        print(f"[Copiar da tela] '{o_que}' via {modelo} ({len(texto)} caracteres)")
        previa = texto if len(texto) <= 300 else texto[:300] + "…"
        return f"📋 Copiei ({len(texto)} caracteres):\n```\n{previa.replace('```', chr(96) * 2)}\n```"
    if ia_falhou:
        return "⚠️ Não consegui ler a tela agora (Gemini indisponível)."
    return f"🤔 Não encontrei “{o_que}” na tela."


def _capturar_para_print(tela=None, janela=None, recorte=None):
    """Lista [(nome, png)]: telas inteiras, uma janela específica e/ou só um recorte.
    Levanta erro em vez de mandar a tela inteira quando não acha o que foi pedido."""
    if janela:
        from acoes.sistema import achar_janelas
        achadas = achar_janelas(janela)
        if not achadas:
            raise RuntimeError(f"não achei nenhuma janela com “{janela}”")
        png = capturar_janela_hwnd(achadas[0]["hwnd"])
        if png is None:
            raise RuntimeError(f"a janela “{achadas[0]['titulo'][:60]}” está minimizada")
        imagens = [("janela.png", png)]
    else:
        imagens = acao_capturar_telas(tela=tela)

    if not recorte:
        return imagens
    for _, png in imagens:          # sem tela definida, procura em uma de cada vez
        cortada = _recortar_por_descricao(png, recorte)
        if cortada:
            return [("recorte.png", cortada)]
    raise RuntimeError(f"não encontrei “{recorte}” na tela")


async def enviar_print_usuario(user_id, tela=None, canal_feedback=None, janela=None, recorte=None):
    import discord

    try:
        if user_id != MEU_USUARIO_ID and tela is None and not janela:
            tela = 1

        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        try:
            imagens = await asyncio.to_thread(_capturar_para_print, tela, janela, recorte)
        except Exception as e:
            aviso = f"⚠️ Não mandei o print: {e}."
            if canal_feedback:
                await canal_feedback.send(aviso)
            else:
                enviar_pv(aviso)
            return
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

        # além do s/n no chat, aceita o atalho de teclado (Ctrl+PgUp / Ctrl+PgDn)
        loop = asyncio.get_running_loop()
        fut_atalho = loop.create_future()

        def _por_atalho(aceitou):
            loop.call_soon_threadsafe(
                lambda: None if fut_atalho.done() else fut_atalho.set_result("s" if aceitou else "n")
            )

        token_atalho = estado.registrar_autorizacao(_por_atalho)
        tarefa_msg = asyncio.ensure_future(
            estado.BOT_CLIENT.wait_for("message", check=check_resposta, timeout=60.0)
        )

        try:
            await asyncio.wait({tarefa_msg, fut_atalho}, timeout=62.0, return_when=asyncio.FIRST_COMPLETED)
            if fut_atalho.done():
                decisao = fut_atalho.result()
            elif tarefa_msg.done():
                decisao = tarefa_msg.result().content.strip().lower()   # levanta TimeoutError se expirou
            else:
                raise asyncio.TimeoutError()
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
        finally:
            estado.remover_autorizacao(token_atalho)
            tarefa_msg.cancel()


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

def _extrair_json(texto):
    import json, re
    m = re.search(r"\{.*\}", texto or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


async def _enviar_imagem_pv(dados, nome, texto):
    import discord
    usuario = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
    await usuario.send(content=texto, file=discord.File(fp=io.BytesIO(dados), filename=nome))

def _capturar_janela_ativa():
    """Devolve (png, titulo) da janela em foco. Levanta RuntimeError se não der."""
    import ctypes
    from ctypes import wintypes
    import mss
    import mss.tools

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd or user32.IsIconic(hwnd):
        raise RuntimeError("nenhuma janela em foco")

    rect = wintypes.RECT()
    # 9 = DWMWA_EXTENDED_FRAME_BOUNDS: retângulo visível, sem a sombra invisível do Win10/11
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))

    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)

    with mss.mss() as sct:
        v = sct.monitors[0]   # área virtual que junta todos os monitores
        left, top = max(rect.left, v["left"]), max(rect.top, v["top"])
        right = min(rect.right, v["left"] + v["width"])
        bottom = min(rect.bottom, v["top"] + v["height"])
        if right - left < 50 or bottom - top < 50:
            raise RuntimeError("janela em foco pequena demais")
        captura = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
        return mss.tools.to_png(captura.rgb, captura.size), buf.value

def acao_onde_clicar(pergunta, monitor=1):
    from PIL import Image, ImageDraw, ImageFont
    from acoes.cerebro import descrever_imagem_gemini

    if not estado.BOT_LOOP:
        return "⚠️ Bot do Discord ainda não está conectado para enviar o print."

    # NOVO: tenta a janela em foco; se falhar, cai para o monitor
    try:
        png, titulo = _capturar_janela_ativa()
    except Exception as e:
        print(f"[Onde clicar] janela em foco falhou ({e}); usando o monitor {monitor}")
        try:
            png = acao_capturar_telas(int(monitor))[0][1]
        except ValueError as e2:
            return f"⚠️ {e2}"
        titulo = ""

    img = Image.open(io.BytesIO(png)).convert("RGB")
    contexto_janela = f"Janela em foco: {titulo}\n" if titulo else ""      # NOVO
    prompt = (
        f"{contexto_janela}Pedido do usuário: {pergunta}\n\n"
        "Olhe a captura e diga onde ele deve clicar. Responda SOMENTE com JSON, sem markdown:\n"
        '{"instrucao": "passo curto em português", '
        '"alvos": [{"rotulo": "nome do elemento", "box_2d": [ymin, xmin, ymax, xmax]}]}\n'
        "Coordenadas normalizadas de 0 a 1000. No máximo 3 alvos, na ordem dos cliques. "
        "Se o elemento não estiver visível, deixe alvos vazio e explique em instrucao o que abrir ou rolar antes."
    )
    sistema = (
        "Você localiza elementos de interface em capturas de tela de um PC Windows. "
        "A caixa deve envolver só o elemento (botão, campo, menu). Nunca invente o que não está visível."
    )
    texto, modelo = descrever_imagem_gemini(
        _para_jpeg(img, largura_max=1600), prompt, max_tokens=1500,
        prompt_sistema=sistema, modelos=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
    )
    if not texto:
        return "⚠️ Não consegui analisar agora (Gemini indisponível)."

    dados = _extrair_json(texto) or {}
    instrucao = str(dados.get("instrucao") or "").strip() or "Veja a marcação no print."

    W, H = img.size
    draw = ImageDraw.Draw(img)
    try:
        fonte = ImageFont.truetype("arialbd.ttf", max(20, H // 40))
    except Exception:
        fonte = ImageFont.load_default()
    esp = max(3, H // 250)
    marcados = []
    for i, a in enumerate((dados.get("alvos") or [])[:3], start=1):
        try:
            y0, x0, y1, x1 = [max(0.0, min(1000.0, float(v))) for v in a["box_2d"]]
        except (KeyError, TypeError, ValueError):
            continue
        x0, x1, y0, y1 = x0 * W / 1000, x1 * W / 1000, y0 * H / 1000, y1 * H / 1000
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        draw.rectangle([x0, y0, x1, y1], outline=(255, 40, 40), width=esp)
        tb = draw.textbbox((0, 0), str(i), font=fonte)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        bx, by = x0, max(0, y0 - th - 14)
        draw.rectangle([bx, by, bx + tw + 14, by + th + 14], fill=(255, 40, 40))
        draw.text((bx + 7, by + 4), str(i), fill="white", font=fonte)
        marcados.append(f"{i}. {a.get('rotulo', '?')}")

    print(f"[Onde clicar] {modelo} | janela='{titulo}' | {len(marcados)} alvo(s)")
    if not marcados:
        return f"🤔 {instrucao}\n(não consegui marcar nada na tela)"

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    try:
        asyncio.run_coroutine_threadsafe(
            _enviar_imagem_pv(buf.getvalue(), "onde_clicar.jpg", f"🎯 **{instrucao}**"),
            estado.BOT_LOOP,
        ).result(timeout=20)
    except Exception as e:
        return f"⚠️ Marquei, mas não consegui enviar o print: `{e}`"
    return f"🎯 {instrucao} (print marcado enviado no seu PV: {', '.join(marcados)})"

def _janela_em_foco():
    """(hwnd, titulo) da janela que está em foco agora."""
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        raise RuntimeError("nenhuma janela em foco")
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return hwnd, buf.value


def janela_existe(hwnd):
    import ctypes
    return bool(ctypes.windll.user32.IsWindow(hwnd))


def capturar_janela_hwnd(hwnd):
    """PNG de uma janela específica, mesmo com outra na frente dela.
    Devolve None se estiver minimizada. Levanta RuntimeError se não conseguir."""
    import ctypes
    from ctypes import wintypes
    from PIL import Image

    try:
        ctypes.windll.user32.SetProcessDPIAware()   # coordenadas reais em telas com escala
    except Exception:
        pass

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    dwmapi = ctypes.WinDLL("dwmapi")

    if user32.IsIconic(hwnd):
        return None

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w < 50 or h < 50:
        raise RuntimeError("janela pequena demais")

    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(bi)
    bi.biWidth, bi.biHeight = w, -h          # altura negativa = imagem de cima para baixo
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0

    hdc_janela = user32.GetWindowDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_janela)
    bmp = gdi32.CreateCompatibleBitmap(hdc_janela, w, h)
    antigo = gdi32.SelectObject(hdc_mem, bmp)
    buf = ctypes.create_string_buffer(w * h * 4)
    try:
        if not user32.PrintWindow(hwnd, hdc_mem, 2):      # 2 = PW_RENDERFULLCONTENT
            raise RuntimeError("PrintWindow falhou")
        gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    finally:
        gdi32.SelectObject(hdc_mem, antigo)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_janela)

    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")

    # tira a borda invisível que o Win10/11 coloca em volta da janela
    frame = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
        l, t = frame.left - rect.left, frame.top - rect.top
        r, b = l + (frame.right - frame.left), t + (frame.bottom - frame.top)
        if 0 <= l < r <= w and 0 <= t < b <= h:
            img = img.crop((l, t, r, b))

    if img.getextrema() == ((0, 0), (0, 0), (0, 0)):      # veio tudo preto
        if user32.GetForegroundWindow() == hwnd:
            return _capturar_janela_ativa()[0]            # está na frente: pega direto da tela
        raise RuntimeError("captura veio preta (janela com aceleração de GPU ou proteção)")

    saida = io.BytesIO()
    img.save(saida, format="PNG")
    return saida.getvalue()


def geometria_telas():
    """Telas na MESMA numeração de acao_capturar_telas (tela 1 = primeira da lista), cada uma
    {"left", "top", "width", "height"} em pixels do desktop."""
    import mss
    with mss.mss() as sct:
        telas = [dict(m) for m in (sct.monitors[1:] if len(sct.monitors) > 1 else sct.monitors)]
    if len(telas) >= 2:
        telas[0], telas[1] = telas[1], telas[0]          # mesma inversão de acao_capturar_telas
    return telas


def acao_capturar_tela_geo(tela=1):
    """Como acao_capturar_telas para uma tela só, mas devolve também a posição dela no desktop:
    (png_bytes, {"left", "top", "width", "height"})."""
    import mss
    import mss.tools

    telas = geometria_telas()
    if tela < 1 or tela > len(telas):
        raise ValueError(f"Tela {tela} não existe (disponíveis: 1 a {len(telas)}).")
    mon = telas[tela - 1]
    with mss.mss() as sct:
        captura = sct.grab(mon)
        return mss.tools.to_png(captura.rgb, captura.size), dict(mon)