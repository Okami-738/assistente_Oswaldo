import re
import ast
import operator
import threading
import asyncio
import numpy as np
import sounddevice as sd
import speech_recognition as sr

from config import MEU_USUARIO_ID, carregar_agenda
import estado
from discord_bot import enviar_pv
from lembretes import processar_lembrete
from acoes.sistema import (
    acao_desligar,
    acao_cancelar_desligamento,
    acao_reiniciar,
    acao_modo_energia,
    acao_status_sistema,
    acao_abrir_programa,
    acao_fechar_programa,
)
from acoes.captura import (
    enviar_print_usuario,
    enviar_camera_usuario,
    enviar_clipboard_usuario,
    acao_copiar_oswaldo,
)
from acoes.midia import acao_tocar_spotify
from acoes.ia_utils import acao_traduzir, obter_previsao
from acoes.cerebro import responder_ia
from acoes.transcricao import transcrever, buscar_contato


def tocar_bip(frequencia=800, duracao=0.15):
    taxa = 44100
    t = np.linspace(0, duracao, int(taxa * duracao), False)
    onda = 0.2 * np.sin(2 * np.pi * frequencia * t)
    sd.play(onda, taxa)
    sd.wait()


def avaliar_matematica_segura(expr):
    operadores = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        elif isinstance(node, ast.BinOp) and type(node.op) in operadores:
            return operadores[type(node.op)](_eval(node.left), _eval(node.right))
        elif isinstance(node, ast.UnaryOp) and type(node.op) in operadores:
            return operadores[type(node.op)](_eval(node.operand))
        raise ValueError("Operação não suportada")

    arvore = ast.parse(expr, mode='eval')
    return _eval(arvore)


def processar_calculo(conta_bruta):
    expr = conta_bruta.lower().strip().rstrip("?.!")
    expr = re.sub(r'(\d),(\d)', r'\1.\2', expr)

    numeros_extenso = {
        r'\bzero\b': '0', r'\bum\b': '1', r'\buma\b': '1',
        r'\bdois\b': '2', r'\bduas\b': '2', r'\btrês\b': '3',
        r'\bquatro\b': '4', r'\bcinco\b': '5', r'\bseis\b': '6',
        r'\bsete\b': '7', r'\boito\b': '8', r'\bnove\b': '9', r'\bdez\b': '10'
    }
    for palavra, digito in numeros_extenso.items():
        expr = re.sub(palavra, digito, expr)

    substituicoes = [
        (r'multiplicado por', '*'),
        (r'\bvezes\b', '*'),
        (r'(?<=\d)\s*[x×]\s*(?=\d)', ' * '),
        (r'dividido por', '/'),
        (r'÷', '/'),
        (r'\bmais\b', '+'),
        (r'somado com|somado a', '+'),
        (r'\bmenos\b', '-'),
        (r'subtraído de', '-'),
    ]
    for padrao, op in substituicoes:
        expr = re.sub(padrao, f' {op} ', expr)

    expr_limpa = re.sub(r'[^0-9+\-*/().\s]', '', expr).strip()
    expr_limpa = re.sub(r'\s+', ' ', expr_limpa)

    try:
        resultado = avaliar_matematica_segura(expr_limpa)
        if isinstance(resultado, float):
            resultado = int(resultado) if resultado.is_integer() else round(resultado, 4)
        resultado_str = str(resultado).replace('.', ',')
        msg_calculo = f"🧮 **Cálculo:** `{expr_limpa}` = **{resultado_str}**"
    except ZeroDivisionError:
        msg_calculo = f"⚠️ **Erro:** `{expr_limpa}` *(divisão por zero)*"
    except Exception:
        msg_calculo = f"⚠️ Não consegui calcular: *\"{conta_bruta}\"*"

    threading.Thread(
        target=enviar_pv,
        args=(msg_calculo,),
        daemon=True
    ).start()


def gravar_ate_silencio(taxa_amostragem=16000, silencio_fim=1.2, timeout_inicio=5.0, max_duracao=15.0):
    duracao_bloco = 0.1
    frames_bloco = int(taxa_amostragem * duracao_bloco)

    blocos = []
    amostras_ruido = []
    falou = False
    tempo_silencio = 0.0
    tempo_total = 0.0

    with sd.InputStream(samplerate=taxa_amostragem, channels=1, dtype='int16', blocksize=frames_bloco) as stream:
        while tempo_total < max_duracao:
            dados, _ = stream.read(frames_bloco)
            bloco = dados.copy()
            blocos.append(bloco)
            tempo_total += duracao_bloco

            rms = float(np.sqrt(np.mean(bloco.astype(np.float32) ** 2)))

            if len(amostras_ruido) < 3:
                amostras_ruido.append(rms)
                continue

            limiar_voz = max(np.mean(amostras_ruido) * 2.2, 300.0)

            if rms > limiar_voz:
                falou = True
                tempo_silencio = 0.0
            else:
                tempo_silencio += duracao_bloco

            if falou and tempo_silencio >= silencio_fim:
                break

            if not falou and tempo_total >= timeout_inicio:
                return None

    return np.concatenate(blocos, axis=0)


def processar_comando_voz(texto, ia_por_padrao=False):
    """Interpreta um comando já transcrito (voz local ou celular) e executa."""
    estado.CONTATOS, estado.CIDADES_CONTATOS = carregar_agenda()
    from acoes.casa import acao_controlar_luz

    try:
        comando = texto.strip()
        comando_limpo = comando.lower().rstrip("?.! ")

        # Exceção única que contém "oswaldo" no nome do comando
        if re.match(r'^copiar\s+os[wv]aldo$', comando_limpo):
            threading.Thread(
                target=lambda: enviar_pv(acao_copiar_oswaldo()),
                daemon=True
            ).start()
            return

        # Objetivo (iniciar / parar) sem precisar dizer "Oswaldo": vai direto para o atalho do cérebro
        inicia_obj = re.match(r'^(?:(?:novo|seu|meu)\s+)?objetivo\b', comando_limpo)
        para_obj = re.match(r'^(?:para|pare|parar|cancela\w*|aborta\w*|interrompe\w*)\s+(?:o\s+|a\s+|esse\s+|essa\s+|este\s+|esta\s+)?(?:objetivo|tarefa)\b', comando_limpo)
        if inicia_obj or para_obj:
            if estado.IA_ATIVA or para_obj:     # cancelar funciona mesmo com a IA desativada
                threading.Thread(
                    target=lambda: enviar_pv(responder_ia(texto, sessao="voz")),
                    daemon=True
                ).start()
            else:
                tocar_bip(300, 0.25)
            return

        # ==========================================================
        # PRIORIDADE MÁXIMA: Mencionou "Oswaldo" -> Vai direto pra IA
        # ==========================================================
        if re.search(r'\bos[wv]aldo\b', texto, re.IGNORECASE):
            if not estado.IA_ATIVA:
                tocar_bip(300, 0.25)
                print("    -> [AVISO] IA desativada (!oswaldo off).")
                return

            print("    -> Encaminhando para IA...")
            tocar_bip(880, 0.1)

            threading.Thread(
                target=lambda: enviar_pv(
                    responder_ia(texto, sessao="voz")
                ),
                daemon=True
            ).start()
            return

        # ==========================================================
        # COMANDOS DIRETOS (Sem prefixo)
        # ==========================================================
        if re.match(r'^desligar(\s+o)?(\s+(pc|computador))?$', comando_limpo):
            enviar_pv(acao_desligar())
            return

        if re.match(r'^reiniciar(\s+o\s+sistema)?$', comando_limpo):
            enviar_pv("🔄 **Reiniciando...**", aguardar=True)
            acao_reiniciar()
            return

        if re.match(r'^cancelar(\s+(o\s+)?desligamento)?$', comando_limpo):
            enviar_pv(acao_cancelar_desligamento())
            return

        if re.match(r'^modo\s+(?:de\s+)?economia(?:\s+de\s+energia)?$', comando_limpo):
            enviar_pv(acao_modo_energia("economia"))
            return

        if re.match(r'^mo[rd]o\s+(?:de\s+)?(?:alto\s+)?desempenho(?:\s+m[áa]ximo)?$', comando_limpo):
            enviar_pv(acao_modo_energia("desempenho"))
            return

        mapa_telas = {
            "1": 1, "um": 1, "uma": 1,
            "2": 2, "dois": 2, "duas": 2,
            "3": 3, "três": 3, "tres": 3,
            "4": 4, "quatro": 4,
        }

        match_print = re.match(
            r'^print(?:\s+(1|2|3|4|um|uma|dois|duas|tr[eê]s|quatro))?(?:\s+(?:para\s+(?:o|a)\s+|pra\s+(?:o|a)\s+)?(.+))?$',
            comando,
            re.IGNORECASE
        )
        if match_print:
            tela_str = match_print.group(1)
            nome_contato = match_print.group(2)
            tela_num = mapa_telas.get(tela_str.lower()) if tela_str else None

            if nome_contato:
                nome_limpo = nome_contato.strip().lower().rstrip("?.!")
                match_fim = re.match(r'^(.+?)\s+(1|2|3|4|um|uma|dois|duas|tr[eê]s|quatro)$', nome_limpo)
                if match_fim and tela_num is None:
                    nome_limpo = match_fim.group(1).strip()
                    tela_num = mapa_telas.get(match_fim.group(2))

                user_id = buscar_contato(nome_limpo, estado.CONTATOS)
                if user_id and estado.BOT_LOOP:
                    asyncio.run_coroutine_threadsafe(
                        enviar_print_usuario(user_id, tela=tela_num),
                        estado.BOT_LOOP
                    )
                else:
                    enviar_pv(f"⚠️ Contato `{nome_limpo}` não encontrado.")
            elif estado.BOT_LOOP:
                asyncio.run_coroutine_threadsafe(
                    enviar_print_usuario(MEU_USUARIO_ID, tela=tela_num),
                    estado.BOT_LOOP
                )
            return

        match_calculo = re.match(r'^quanto\s+[eé](?:\s+que\s+[eé])?\s+(.+)$', comando, re.IGNORECASE)
        if match_calculo:
            processar_calculo(match_calculo.group(1))
            return
        
        match_luz = re.match(
            r'^(ligar|liga|acender|desligar|apagar|apaga|desliga|desligue|acenda)\s+(?:a\s+|as\s+)?(?:luz|l[aâ]mpada)(?:\s+(?:do|da|de)\s+(.+))?$',
            comando_limpo,
            re.IGNORECASE,
        )
        if match_luz:
            verbo = match_luz.group(1).lower()
            comodo = (match_luz.group(2) or "quarto").strip()
            acao = "ligar" if verbo in ("ligar", "acender", "acenda", "liga", "ligue", "acenda") else "desligar"
            threading.Thread(
                target=lambda: enviar_pv(acao_controlar_luz(acao, comodo)),
                daemon=True,
            ).start()
            return
        
        match_lembrete = re.match(r'^me\s+lembr[ae]\s+(?:de\s+)?(.+)$', comando, re.IGNORECASE)
        if match_lembrete:
            processar_lembrete(match_lembrete.group(1))
            return

        match_spotify = re.match(r'^(?:ouvir|tocar)\s+(.+)$', comando, re.IGNORECASE)
        if match_spotify:
            musica = match_spotify.group(1).strip().rstrip("?.!")
            threading.Thread(
                target=acao_tocar_spotify,
                args=(musica,),
                daemon=True
            ).start()
            enviar_pv(f"🎵 **Tocando no Spotify:** `{musica}`")
            return

        if re.match(r'^status(\s+do\s+pc)?$', comando_limpo):
            threading.Thread(
                target=lambda: enviar_pv(acao_status_sistema()),
                daemon=True
            ).start()
            return

        if re.match(r'^traduzir(\s+texto)?$', comando_limpo):
            threading.Thread(
                target=lambda: enviar_pv(acao_traduzir()),
                daemon=True
            ).start()
            return

        match_camera = re.match(
            r'^c[âa]mera(?:\s+(?:para\s+(?:o|a)\s+|pra\s+(?:o|a)\s+)?(.+))?$',
            comando,
            re.IGNORECASE
        )
        if match_camera:
            nome_contato = match_camera.group(1)

            if nome_contato:
                nome_limpo = nome_contato.strip().lower().rstrip("?.!")
                user_id = buscar_contato(nome_limpo, estado.CONTATOS)
                if user_id and estado.BOT_LOOP:
                    asyncio.run_coroutine_threadsafe(
                        enviar_camera_usuario(user_id),
                        estado.BOT_LOOP
                    )
                else:
                    enviar_pv(f"⚠️ Contato `{nome_limpo}` não encontrado.")
            elif estado.BOT_LOOP:
                asyncio.run_coroutine_threadsafe(
                    enviar_camera_usuario(MEU_USUARIO_ID),
                    estado.BOT_LOOP
                )
            return

        match_colar = re.match(
            r'^colar(?:\s+(?:para\s+(?:o|a)\s+|pra\s+(?:o|a)\s+)?(.+))?$',
            comando,
            re.IGNORECASE
        )
        if match_colar:
            nome_contato = match_colar.group(1)

            if nome_contato:
                nome_limpo = nome_contato.strip().lower().rstrip("?.!")
                user_id = buscar_contato(nome_limpo, estado.CONTATOS)
                if user_id and estado.BOT_LOOP:
                    asyncio.run_coroutine_threadsafe(
                        enviar_clipboard_usuario(user_id),
                        estado.BOT_LOOP
                    )
                else:
                    enviar_pv(f"⚠️ Contato `{nome_limpo}` não encontrado.")
            elif estado.BOT_LOOP:
                asyncio.run_coroutine_threadsafe(
                    enviar_clipboard_usuario(MEU_USUARIO_ID),
                    estado.BOT_LOOP
                )
            return

        match_abrir = re.match(r'^abr(?:ir|a|e)\s+(?:o\s+|a\s+)?(.+)$', comando, re.IGNORECASE)
        if match_abrir:
            programa = match_abrir.group(1).strip().rstrip("?.!")
            threading.Thread(
                target=lambda: enviar_pv(acao_abrir_programa(programa)),
                daemon=True
            ).start()
            return

        match_fechar = re.match(r'^fech(?:ar|a|e)\s+(?:o\s+|a\s+|os\s+|as\s+)?(.+)$', comando, re.IGNORECASE)
        if match_fechar:
            programa = match_fechar.group(1).strip().rstrip("?.!")
            threading.Thread(
                target=lambda: enviar_pv(acao_fechar_programa(programa)),
                daemon=True
            ).start()
            return

        if comando_limpo.startswith(("previsão", "previsao")):
            eh_amanha = "amanhã" in comando_limpo or "amanha" in comando_limpo
            threading.Thread(
                target=lambda: enviar_pv(obter_previsao(amanha=eh_amanha)),
                daemon=True
            ).start()
            return

        if ia_por_padrao and estado.IA_ATIVA:
            print("    -> Sem comando direto; encaminhando para IA...")
            threading.Thread(
                target=lambda: enviar_pv(responder_ia(texto, sessao="voz")),
                daemon=True
            ).start()
            return

        tocar_bip(300, 0.25)
        print(f"    -> [AVISO] Comando ignorado: '{texto}'")

    except Exception as e:
        print(f"[ERRO]: {e}")


def ouvir_e_processar():
    print("\n[1] Atalho acionado!")
    reconhecedor = sr.Recognizer()
    taxa_amostragem = 16000

    try:
        tocar_bip(880, 0.15)
        print("[2] Ouvindo...")
        gravacao = gravar_ate_silencio(taxa_amostragem=taxa_amostragem)

        if gravacao is None:
            tocar_bip(300, 0.25)
            print("    -> [AVISO] Nenhuma fala detectada (timeout).")
            return

        tocar_bip(550, 0.15)

        texto = transcrever(gravacao, taxa_amostragem)
        print(f"    -> Transcrito: '{texto}'")

        processar_comando_voz(texto)
    except sr.UnknownValueError:
        tocar_bip(300, 0.3)
        print("[ERRO] Não entendi o áudio.")
    except Exception as e:
        print(f"[ERRO]: {e}")