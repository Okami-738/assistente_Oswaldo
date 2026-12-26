import os
import re
import io
import time
import threading
import asyncio
from datetime import datetime

from config import (
    DISCORD_BOT_TOKEN,
    MEU_USUARIO_ID,
    MEU_SERVIDOR_ID,
    PASTA_HISTORICO,
    carregar_agenda,
    carregar_programas,
    carregar_permissoes_musica,
    alternar_permissao_musica,
    carregar_permissoes_luz,
    alternar_permissao_luz,
)
import estado
estado.CONTATOS, estado.CIDADES_CONTATOS = carregar_agenda()
estado.PERMISSOES_MUSICA = carregar_permissoes_musica()
estado.PERMISSOES_LUZ = carregar_permissoes_luz()
from acoes.cerebro import responder_ia


def _ler_em_voz_alta(texto):
    """Se a leitura em voz alta estiver ligada (Ctrl+F8 / !falar), lê a mensagem que acabei de mandar para o dono."""
    try:
        from voz import tts_falar
        tts_falar(texto)
    except Exception as e:
        print(f"[ERRO Voz] {e}")


async def _enviar_pv_async(mensagem):
    for _ in range(20):
        if estado.BOT_CLIENT and estado.BOT_CLIENT.is_ready():
            break
        await asyncio.sleep(0.5)

    try:
        if estado.MEU_USER_CACHE is None:
            estado.MEU_USER_CACHE = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
        await estado.MEU_USER_CACHE.send(mensagem)
        print(f"[PV] Enviado: {mensagem}")
        _ler_em_voz_alta(mensagem)
    except Exception as e:
        print(f"[ERRO PV]: {e}")


def enviar_pv(mensagem, aguardar=False):
    if estado.PAINEL:
        estado.PAINEL(mensagem)
    if not estado.DISCORD_ATIVO:
        _ler_em_voz_alta(mensagem)
        return

    for _ in range(20):
        if estado.BOT_LOOP and estado.BOT_CLIENT and estado.BOT_CLIENT.is_ready():
            break
        time.sleep(0.5)

    if estado.BOT_LOOP:
        futuro = asyncio.run_coroutine_threadsafe(_enviar_pv_async(mensagem), estado.BOT_LOOP)
        if aguardar:
            try:
                futuro.result(timeout=4)
            except Exception:
                pass


async def _editar_pv_async(msg, texto):
    import discord
    try:
        await msg.edit(content=texto)
    except discord.NotFound:          # a mensagem foi apagada: manda outra
        return await msg.channel.send(texto)
    except Exception as e:
        print(f"[ERRO PV editar]: {e}")
    return msg


def atualizar_pv(msg, texto):
    """Mensagem de andamento na DM: envia na primeira vez (msg=None) e depois só edita.
    Devolve a mensagem para a próxima chamada. Não lê em voz alta."""
    if estado.PAINEL_ANDAMENTO:
        estado.PAINEL_ANDAMENTO(texto)
    if not (estado.BOT_LOOP and estado.BOT_CLIENT and estado.BOT_CLIENT.is_ready()):
        return msg

    async def _fazer():
        if msg is not None:
            return await _editar_pv_async(msg, texto)
        if estado.MEU_USER_CACHE is None:
            estado.MEU_USER_CACHE = await estado.BOT_CLIENT.fetch_user(MEU_USUARIO_ID)
        return await estado.MEU_USER_CACHE.send(texto)

    try:
        return asyncio.run_coroutine_threadsafe(_fazer(), estado.BOT_LOOP).result(timeout=10)
    except Exception as e:
        print(f"[ERRO PV andamento]: {e}")
        return msg


def obter_origem_canal(canal):
    guild = getattr(canal, "guild", None)
    if guild is None:
        return "DM"
    return f"{guild.name} #{canal.name}"


def registrar_mensagem_contato(nome_contato, user_id, username, origem, conteudo, anexos=None):
    os.makedirs(PASTA_HISTORICO, exist_ok=True)

    nome_seguro = re.sub(r'[\\/*?:"<>|]', "_", nome_contato.strip().lower()) or str(user_id)
    caminho_arquivo = os.path.join(PASTA_HISTORICO, f"{nome_seguro}.txt")

    data_hora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    linhas = [f"[{data_hora}] ({origem}) {username}:"]

    if conteudo:
        linhas.append(f"  Texto: {conteudo}")
    if anexos:
        linhas.append(f"  Anexos: {', '.join(anexos)}")
    if not conteudo and not anexos:
        linhas.append("  [Mensagem sem texto ou anexo]")

    bloco = "\n".join(linhas) + "\n" + ("-" * 50) + "\n"

    with estado.lock_historico:
        with open(caminho_arquivo, "a", encoding="utf-8") as f:
            f.write(bloco)


def registrar_resposta_contato(user_id, origem, conteudo="", anexos=None, nome_contato=None):
    if user_id == MEU_USUARIO_ID or user_id not in estado.CONTATOS.values():
        return

    if not nome_contato:
        nome_contato = next(
            (nome for nome, uid in estado.CONTATOS.items() if uid == user_id),
            str(user_id)
        )

    registrar_mensagem_contato(
        nome_contato=nome_contato,
        user_id=user_id,
        username="Oswaldo",
        origem=origem,
        conteudo=(conteudo or "").strip(),
        anexos=anexos or [],
    )


async def _enviar_e_registrar_contato(canal, user_id, texto, anexos=None):
    await canal.send(texto)
    if user_id == MEU_USUARIO_ID:
        _ler_em_voz_alta(texto)
    await asyncio.to_thread(
        registrar_resposta_contato,
        user_id,
        obter_origem_canal(canal),
        texto,
        anexos,
    )


async def _atender_noticias(canal, user_id, pedido):
    """Responde ao pedido de notícias. A busca e o resumo levam alguns segundos, então rodam fora do loop do bot."""
    from acoes.ia_utils import noticias_gerar_partes
    tipo, temas = pedido
    if tipo == "recusar":
        await _enviar_e_registrar_contato(canal, user_id, "Beleza! Se quiser depois, é só pedir `notícias`.")
        return
    await _enviar_e_registrar_contato(canal, user_id, "🔎 Buscando as notícias...")
    try:
        async with canal.typing():
            partes = await asyncio.to_thread(noticias_gerar_partes, temas)
    except Exception as e:
        partes = [f"⚠️ Não consegui buscar as notícias agora: {e}"]
    for parte in partes:
        await _enviar_e_registrar_contato(canal, user_id, parte)


async def limpar_pv_usuario(user_id=MEU_USUARIO_ID, limite=100, ignorar_id=None):
    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        canal_dm = usuario.dm_channel or await usuario.create_dm()

        apagadas = 0
        async for msg in canal_dm.history(limit=limite):
            if msg.author.id == estado.BOT_CLIENT.user.id and msg.id != ignorar_id:
                await msg.delete()
                apagadas += 1
                await asyncio.sleep(0.35)

        return apagadas
    except Exception as e:
        print(f"[ERRO Limpar PV]: {e}")
        return -1


async def apagar_ultima_mensagem_canal(canal):
    async for msg in canal.history(limit=50):
        if msg.author.id == estado.BOT_CLIENT.user.id:
            await msg.delete()
            return True
    return False


async def resolver_contato_letra(letra, canal_feedback):
    letra = letra.lower()
    correspondencias = [
        (nome, uid) for nome, uid in estado.CONTATOS.items()
        if nome.lower().startswith(letra)
    ]

    if not correspondencias:
        await canal_feedback.send(f"⚠️ Nenhum contato encontrado começando com **`{letra.upper()}`**.")
        return None, None

    if len(correspondencias) > 1:
        nomes = ", ".join(f"**{n.capitalize()}**" for n, _ in correspondencias)
        await canal_feedback.send(f"⚠️ Mais de um contato começa com **`{letra.upper()}`**: {nomes}.")
        return None, None

    return correspondencias[0]


async def apagar_ultima_mensagem_contato(letra, canal_feedback):
    nome_contato, user_id = await resolver_contato_letra(letra, canal_feedback)
    if not user_id:
        return

    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        canal_dm = usuario.dm_channel or await usuario.create_dm()
        apagou = await apagar_ultima_mensagem_canal(canal_dm)

        if apagou:
            await canal_feedback.send(
                f"🗑️ Última mensagem apagada na DM de **{nome_contato.capitalize()}**.",
                delete_after=5
            )
        else:
            await canal_feedback.send(
                f"⚠️ Nenhuma mensagem recente minha encontrada na DM de **{nome_contato.capitalize()}**."
            )
    except Exception as e:
        await canal_feedback.send(f"⚠️ Erro ao apagar mensagem: `{e}`")


async def limpar_conversa_contato(letra, canal_feedback):
    nome_contato, user_id = await resolver_contato_letra(letra, canal_feedback)
    if not user_id:
        return
    usuario = await estado.BOT_CLIENT.fetch_user(user_id)
    aviso = await canal_feedback.send(f"🧹 **Limpando conversa com {usuario.name}...**")
    total = await limpar_pv_usuario(user_id=user_id, limite=100, ignorar_id=aviso.id)

    if total >= 0:
        await aviso.edit(
            content=f"✅ **{total} mensagem(ns)** apagada(s) na DM de **{usuario.name}**."
        )
    else:
        await aviso.edit(
            content=f"⚠️ Não foi possível limpar a DM de **{usuario.name}**."
        )

    
async def enviar_mensagem_contato(letra, texto_msg, canal_feedback):
    import discord

    letra = letra.lower()
    correspondencias = [
        (nome, uid) for nome, uid in estado.CONTATOS.items()
        if nome.lower().startswith(letra)
    ]

    if not correspondencias:
        await canal_feedback.send(f"⚠️ Nenhum contato encontrado começando com **`{letra.upper()}`**.")
        return

    if len(correspondencias) > 1:
        nomes = ", ".join(f"**{n.capitalize()}**" for n, _ in correspondencias)
        await canal_feedback.send(f"⚠️ Mais de um contato começa com **`{letra.upper()}`**: {nomes}.")
        return

    nome_contato, user_id = correspondencias[0]

    try:
        usuario = await estado.BOT_CLIENT.fetch_user(user_id)
        await usuario.send(texto_msg)
        await asyncio.to_thread(
            registrar_resposta_contato,
            user_id,
            "DM",
            texto_msg,
            None,
            nome_contato,
        )
        await canal_feedback.send(f"✅ Mensagem enviada para **{nome_contato.capitalize()}**:\n> {texto_msg}")
        print(f"[DM Enviada] Para {nome_contato} ({user_id}): {texto_msg}")
    except discord.Forbidden:
        await canal_feedback.send(f"❌ Não consegui enviar DM para **{nome_contato.capitalize()}** (DMs bloqueadas ou sem servidor em comum).")
    except Exception as e:
        await canal_feedback.send(f"⚠️ Erro ao enviar mensagem: `{e}`")


def iniciar_bot_discord():
    import discord
    from acoes.captura import (
        acao_capturar_telas,
        enviar_print_usuario,
        processar_comando_camera,
        acao_copiar_oswaldo,
        acao_copiar_da_tela,
    )
    from acoes.ia_utils import (
        obter_previsao,
        processar_comando_situacao,
        acao_traduzir,
        acao_processar_texto,
    )
    from acoes.midia import (
        acao_tocar_spotify,
        acao_assistir_youtube,
    )
    from acoes.sistema import (
        acao_desligar,
        acao_cancelar_desligamento,
        acao_reiniciar,
        acao_abrir_programa,
        acao_fechar_programa,
        acao_listar_abertos,
        acao_status_sistema,
        acao_limpar_self_discord,
    )
    from acoes.monitor import (
        tem_monitor_aguardando,
        responder_confirmacao_monitor,
    )


    print("[Bot Discord] Iniciando conexão...")
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    estado.BOT_CLIENT = client
    estado.BOT_LOOP = loop

    @client.event
    async def on_ready():
        print(f"[Bot Discord] Online como {client.user}")
        await _enviar_pv_async("✅ **Oswaldo iniciado**")

    @client.event
    async def on_message(message):
        if message.author.bot:
            return
        estado.CONTATOS, estado.CIDADES_CONTATOS = carregar_agenda()

        eh_dono = (message.author.id == MEU_USUARIO_ID)
        eh_contato = (message.author.id in estado.CONTATOS.values())

        if not (eh_dono or eh_contato):
            return

        if message.guild is not None and MEU_SERVIDOR_ID and message.guild.id != MEU_SERVIDOR_ID:
            return

        nome_contato = None
        if eh_contato and not eh_dono:
            nome_contato = next(
                (nome for nome, uid in estado.CONTATOS.items() if uid == message.author.id),
                message.author.name
            )
            origem = obter_origem_canal(message.channel)
            anexos = [att.url for att in message.attachments]

            await asyncio.to_thread(
                registrar_mensagem_contato,
                nome_contato,
                message.author.id,
                message.author.name,
                origem,
                message.content.strip(),
                anexos
            )

        # IA conversacional: disponível para o proprietário e contatos.
        match_ia = re.match(
            r'^osw[\s,.:;-]+(.+)$',
            message.content.strip(),
            re.IGNORECASE | re.DOTALL
        )

        if match_ia:#se teve o prefixo e nenhum comando
            if not estado.IA_ATIVA:
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "to em modo subconsciente, fala com o Okami"
                )
                return

            pergunta = match_ia.group(1).strip()

            if not pergunta:
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "Pode falar, estou ouvindo."
                )
                return

            if eh_dono:
                from acoes.ia_utils import noticias_interpretar
                pedido_noticias = noticias_interpretar(pergunta, mensagem_privada=(message.guild is None))
                if pedido_noticias:
                    await _atender_noticias(message.channel, message.author.id, pedido_noticias)
                    return

            nome_pessoa = "Okami / Gustavo" if eh_dono else nome_contato
            sessao = f"discord:{message.channel.id}:{message.author.id}"

            async with message.channel.typing():
                resposta = await asyncio.to_thread(
                    responder_ia,
                    pergunta,
                    sessao,
                    message.author.id,
                    nome_pessoa,
                )

            await _enviar_e_registrar_contato(
                message.channel,
                message.author.id,
                resposta
            )
            return

        comando = message.content.strip().lower()

        if comando == "!limpar":
            aviso = await message.channel.send("🧹 **Limpando conversa...**")
            total = await limpar_pv_usuario(user_id=message.author.id, limite=100, ignorar_id=aviso.id)

            if eh_dono and message.guild is not None:
                await message.channel.purge(limit=100)
                await message.channel.send(
                    f"✅ **{total} mensagem(ns)** apagada(s) do PV e canal limpo.",
                    delete_after=5
                )
            else:
                msg_limpar = f"✅ **{total} mensagem(ns)** minha(s) apagada(s) da nossa conversa."
                await aviso.edit(
                    content=msg_limpar,
                    delete_after=5
                )
                if eh_contato and not eh_dono:
                    await asyncio.to_thread(
                        registrar_resposta_contato,
                        message.author.id,
                        obter_origem_canal(message.channel),
                        msg_limpar,
                    )
            return

        if comando == "!camera" or (comando == "camera" and message.guild is None):
            if not estado.CAMERA_ATIVA:
                await _enviar_e_registrar_contato(message.channel, message.author.id, "🚫 vai tomar no cu porra")
                return
            await processar_comando_camera(message)
            return

        if comando in ("!previsao", "!previsão", "!previsao amanha", "!previsão amanhã", "!previsao amanhã", "!previsão amanha"):
            eh_amanha = "amanh" in comando
            resposta = await asyncio.to_thread(
                obter_previsao,
                eh_amanha,
                message.author.id,
                message.author.display_name
            )
            await _enviar_e_registrar_contato(message.channel, message.author.id, resposta)
            return
        

        if comando in ("!situacao", "!situação", "ver minha situacao", "ver minha situação"):
            if not estado.CAMERA_ATIVA:
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "🚫 A câmera está desativada no momento."
                )
                return
            await processar_comando_situacao(message)
            return

        
        if comando.startswith(("!ouvir ", "!tocar ")):
            if not eh_dono and not estado.PERMISSOES_MUSICA.get(message.author.id, False):
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "🚫 Você não tem permissão para colocar música."
                )
                return

            partes = message.content.strip().split(maxsplit=1)
            if len(partes) < 2 or not partes[1].strip():
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "⚠️ Uso correto: `!ouvir <nome da música>`"
                )
                return

            musica = partes[1].strip()
            nome_solicitante = None
            solicitado_por_id = None
            if not eh_dono:
                nome_solicitante = next(
                    (n.capitalize() for n, uid in estado.CONTATOS.items() if uid == message.author.id),
                    message.author.display_name
                )
                solicitado_por_id = message.author.id

            threading.Thread(
                target=acao_tocar_spotify,
                args=(musica, message.channel, nome_solicitante, solicitado_por_id),
                daemon=True
            ).start()
            return




        if comando == "!luz" or comando.startswith("!luz "):
            if not eh_dono and not estado.PERMISSOES_LUZ.get(message.author.id, False):
                await _enviar_e_registrar_contato(
                    message.channel,
                    message.author.id,
                    "🚫 Você não tem permissão para controlar a luz."
                )
                return

            from acoes.casa import acao_controlar_luz
            partes = comando.split()
            mapa_acao = {"on": "ligar", "ligar": "ligar", "off": "desligar", "desligar": "desligar"}
            acao = mapa_acao.get(partes[1], "alternar") if len(partes) > 1 else "alternar"
            comodo = partes[2] if len(partes) > 2 else "quarto"
            resposta = await asyncio.to_thread(acao_controlar_luz, acao, comodo)
            await _enviar_e_registrar_contato(message.channel, message.author.id, resposta)
            return

        # Daqui para baixo, APENAS você pode executar os comandos
        if not eh_dono:
            return

        # s/n de qualquer autorização pendente (monitor, temperatura...); a da câmera tem fluxo próprio
        if message.guild is None and comando in ("s", "sim", "y", "yes", "n", "não", "nao", "no") and estado.tem_autorizacao_pendente() and not (estado.CAMERA_LOCK and estado.CAMERA_LOCK.locked()):
            aceitou = comando in ("s", "sim", "y", "yes")
            houve, texto = await asyncio.to_thread(estado.responder_autorizacao, aceitou)
            if houve and texto:
                await message.channel.send(texto)
            return

        # leitura em voz alta das mensagens do Oswaldo: `!falar` alterna (também aceita on/off); Ctrl+F8 no PC faz o mesmo
        m_falar = re.match(r"^!falar(?:\s+(on|off|ligar|desligar|ativar|desativar))?$", comando)
        if m_falar:
            from voz import tts_comando_falar
            await message.channel.send(tts_comando_falar(m_falar.group(1)))
            return

        # consumo do Gemini hoje, por chave e modelo, e quando a cota zera
        if comando == "!uso":
            from acoes import gemini_chaves
            await message.channel.send(gemini_chaves.resumo_uso())
            return

        # notícias do dia: `notícias`, `notícias jogos`...; "sim"/"não" respondem à oferta da manhã (só no privado)
        from acoes.ia_utils import noticias_interpretar
        pedido_noticias = noticias_interpretar(message.content, mensagem_privada=(message.guild is None))
        if pedido_noticias:
            await _atender_noticias(message.channel, message.author.id, pedido_noticias)
            return

        
        if comando in ("!camera off", "!camera desativar"):
            estado.CAMERA_ATIVA = False
            await message.channel.send("🔒 Comando `!camera` **desativado**.")

        elif comando in ("!camera on", "!camera ativar"):
            estado.CAMERA_ATIVA = True
            await message.channel.send("🔓 Comando `!camera` **ativado**.")

        elif comando == "!oswaldo off":
            estado.IA_ATIVA = False
            await message.channel.send("🔒 Respostas com IA **desativadas**.")
            return

        elif comando == "!oswaldo on":
            estado.IA_ATIVA = True
            await message.channel.send("🔓 Respostas com IA **ativadas**.")
            return

        elif comando == "!desligar":
            await message.channel.send(acao_desligar())

        if comando == "!apagar":
            apagou = await apagar_ultima_mensagem_canal(message.channel)
            if apagou:
                await message.channel.send("🗑️ Última mensagem apagada.", delete_after=4)
            else:
                await message.channel.send("⚠️ Nenhuma mensagem recente minha encontrada aqui.", delete_after=4)
            return

        match_apagar = re.match(r'^!apagar-([a-zA-Z])$', comando)
        if match_apagar:
            await apagar_ultima_mensagem_contato(match_apagar.group(1), message.channel)
            return

        match_limpar = re.match(r'^!limpar-([a-zA-Z])$', comando)
        if match_limpar:
            await limpar_conversa_contato(match_limpar.group(1), message.channel)
            return
        
        match_limpar_self = re.match(r'^!limpar-self(?:\s+(\d+))?$', comando)
        if match_limpar_self:
            qtd = int(match_limpar_self.group(1)) if match_limpar_self.group(1) else 15
            await asyncio.sleep(0.4)  # Aguarda você soltar o Enter antes de segurar o Shift
            total = await asyncio.to_thread(acao_limpar_self_discord, qtd)
            if total >= 0:
                await message.channel.send(
                    f"🗑️ **{total} mensagem(ns)** sua(s) apagada(s).",
                    delete_after=4
                )
            else:
                await message.channel.send("⚠️ Erro ao tentar clicar nas mensagens do Discord.", delete_after=4)
            return

        elif comando.startswith(("!ouvir ", "!tocar ")):
            partes = message.content.strip().split(maxsplit=1)
            if len(partes) < 2 or not partes[1].strip():
                await message.channel.send("⚠️ Uso correto: `!ouvir <nome da música>`")
                return

            musica = partes[1].strip()
            threading.Thread(
                target=acao_tocar_spotify,
                args=(musica,),
                daemon=True
            ).start()
            await message.channel.send(f"🎵 **Tocando no Spotify:** `{musica}`")

        match_perm_luz = re.match(r'^!luz-([^\W\d_])$', comando)
        if match_perm_luz:
            nome_contato, user_id = await resolver_contato_letra(match_perm_luz.group(1), message.channel)
            if not user_id:
                return

            novo_status = await asyncio.to_thread(alternar_permissao_luz, nome_contato)
            if novo_status is None:
                await message.channel.send(f"⚠️ Não consegui atualizar **`{nome_contato}`** no `contatos.json`.")
                return

            estado.PERMISSOES_LUZ[user_id] = novo_status
            estado_txt = "✅ **PODE** controlar a luz" if novo_status else "🚫 **NÃO PODE** controlar a luz"
            await message.channel.send(f"💡 **{nome_contato.capitalize()}:** {estado_txt}.")
            return

        match_perm_musica = re.match(r'^!(?:tocar|ouvir)-([^\W\d_])$', comando)
        if match_perm_musica:
            nome_contato, user_id = await resolver_contato_letra(match_perm_musica.group(1), message.channel)
            if not user_id:
                return

            novo_status = await asyncio.to_thread(alternar_permissao_musica, nome_contato)
            if novo_status is None:
                await message.channel.send(f"⚠️ Não consegui atualizar **`{nome_contato}`** no `contatos.json`.")
                return

            estado.PERMISSOES_MUSICA[user_id] = novo_status
            estado_txt = "✅ **PODE** tocar música" if novo_status else "🚫 **NÃO PODE** tocar música"
            await message.channel.send(f"🎵 **{nome_contato.capitalize()}:** {estado_txt}.")
            return

        elif comando.startswith("!watch "):
            partes = message.content.strip().split(maxsplit=1)
            if len(partes) < 2 or not partes[1].strip():
                await message.channel.send("⚠️ Uso correto: `!watch <link do vídeo>`")
                return

            url = partes[1].strip("<>").strip()
            if "youtube.com" not in url.lower() and "youtu.be" not in url.lower():
                await message.channel.send("⚠️ Envie um link válido do YouTube.")
                return

            threading.Thread(
                target=acao_assistir_youtube,
                args=(url,),
                daemon=True
            ).start()
            await message.channel.send("**Abrindo vídeo...**")

        elif comando == "!cancelar":
            await message.channel.send(acao_cancelar_desligamento())

        elif comando.startswith("!abrir"):
            partes = message.content.strip().split(maxsplit=1)
            if len(partes) < 2 or not partes[1].strip():
                programas = carregar_programas()
                lista = ", ".join(f"`{k}`" for k in programas.keys()) or "nenhum"
                await message.channel.send(f"⚠️ Uso: `!abrir <programa>`\n**Cadastrados:** {lista}")
                return

            programa = partes[1].strip()
            resposta = await asyncio.to_thread(acao_abrir_programa, programa)
            await message.channel.send(resposta)

        match_msg = re.match(r'^!msg-([a-zA-Z])\s+(.+)$', message.content.strip(), flags=re.DOTALL)
        if match_msg:
            letra = match_msg.group(1)
            texto_msg = match_msg.group(2).strip()
            await enviar_mensagem_contato(letra, texto_msg, message.channel)
            return

        elif comando == "!print":
            try:
                imagens = acao_capturar_telas()
                arquivos = [
                    discord.File(fp=io.BytesIO(dados), filename=nome)
                    for nome, dados in imagens
                ]
                await message.channel.send(
                    content=f"🖥️ **Captura de {len(arquivos)} tela(s):**",
                    files=arquivos
                )
            except Exception as e:
                await message.channel.send(f"⚠️ Erro ao capturar tela: `{e}`")

        elif comando.startswith(("!print janela ", "!print corta ")):
            _, tipo, alvo = comando.split(" ", 2)
            chave = "janela" if tipo == "janela" else "recorte"
            await enviar_print_usuario(MEU_USUARIO_ID, canal_feedback=message.channel, **{chave: alvo.strip()})

        elif comando.startswith("!print "):
            alvo = comando.replace("!print ", "", 1).strip()
            user_id = estado.CONTATOS.get(alvo) or (int(alvo) if alvo.isdigit() else None)
            if not user_id:
                await message.channel.send(f"⚠️ Contato `{alvo}` não encontrado na agenda.")
                return
            await enviar_print_usuario(user_id, canal_feedback=message.channel)

        elif comando == "!reiniciar":
            await message.channel.send("🔄 **Reiniciando...**")
            acao_reiniciar()

        elif comando == "!abertos":
            resposta = await asyncio.to_thread(acao_listar_abertos)
            await message.channel.send(resposta)

        elif comando.startswith("!fechar"):
            partes = message.content.strip().split(maxsplit=1)
            if len(partes) < 2 or not partes[1].strip():
                await message.channel.send("⚠️ Uso correto: `!fechar <nome do programa>`")
                return

            alvo = partes[1].strip()
            resposta = await asyncio.to_thread(acao_fechar_programa, alvo)
            await message.channel.send(resposta)

        elif comando == "!status":
            resposta = await asyncio.to_thread(acao_status_sistema)
            await message.channel.send(resposta)

        elif comando == "!traduzir" or comando.startswith("!traduzir "):
            partes = message.content.strip().split(maxsplit=1)
            texto_alvo = partes[1] if len(partes) > 1 else None
            resposta = await asyncio.to_thread(acao_traduzir, texto_alvo)
            await message.channel.send(resposta)
        elif comando == "!copiar oswaldo":
            resposta = await asyncio.to_thread(acao_copiar_oswaldo)
            await message.channel.send(resposta)

        elif comando.startswith("!copiar "):
            o_que = message.content.strip().split(maxsplit=1)[1]
            resposta = await asyncio.to_thread(acao_copiar_da_tela, o_que)
            await message.channel.send(resposta)

        elif comando.split(" ", 1)[0] in ("!resumir", "!corrigir", "!explicar"):
            partes = message.content.strip().split(maxsplit=1)
            texto_alvo = partes[1] if len(partes) > 1 else None
            resposta = await asyncio.to_thread(acao_processar_texto, partes[0][1:], texto_alvo)
            await message.channel.send(resposta)

    try:
        loop.run_until_complete(client.start(DISCORD_BOT_TOKEN))
    except Exception as e:
        print(f"[ERRO Bot Discord]: {e}")