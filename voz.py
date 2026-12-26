import re
import ast
import operator
import threading
import json
import os
import queue
import subprocess
import asyncio
import numpy as np
import sounddevice as sd
import speech_recognition as sr
import ctypes
import queue
import time

from config import MEU_USUARIO_ID, PASTA_CONFIG, carregar_agenda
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


_fila_aviso = queue.Queue()
_aviso_iniciado = False
_aviso_lock = threading.Lock()


def _loop_aviso():
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.93)
    root.configure(bg="#1b1b1f")

    quadro = tk.Frame(root, bg="#1b1b1f", padx=20, pady=10)
    quadro.pack()
    ponto = tk.Label(quadro, text="●", font=("Segoe UI", 14), fg="#ff4d4d", bg="#1b1b1f")
    ponto.pack(side="left", padx=(0, 10))
    rotulo = tk.Label(quadro, text="", font=("Segoe UI", 14, "bold"), fg="white", bg="#1b1b1f")
    rotulo.pack(side="left")

    user32 = ctypes.windll.user32
    prazo = {"fim": 0}

    def _mostrar(texto):
        rotulo.config(text=texto)
        root.update_idletasks()
        x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
        root.geometry(f"+{x}+30")
        root.deiconify()
        root.update()
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        # TOOLWINDOW | NOACTIVATE (não rouba foco) | TRANSPARENT (clique atravessa)
        estilo = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, estilo | 0x80 | 0x08000000 | 0x20)
        # HWND_TOPMOST, sem mover, sem redimensionar, sem ativar
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)

    def _poll():
        try:
            while True:
                cmd, texto = _fila_aviso.get_nowait()
                if cmd == "mostrar":
                    _mostrar(texto)
                    prazo["fim"] = time.time() + 25   # segurança: some sozinho
                else:
                    root.withdraw()
                    prazo["fim"] = 0
        except queue.Empty:
            pass
        if prazo["fim"] and time.time() > prazo["fim"]:
            root.withdraw()
            prazo["fim"] = 0
        root.after(50, _poll)

    root.after(50, _poll)
    root.mainloop()


def mostrar_aviso(texto="Ouvindo..."):
    global _aviso_iniciado
    with _aviso_lock:
        if not _aviso_iniciado:
            threading.Thread(target=_loop_aviso, daemon=True).start()
            _aviso_iniciado = True
    _fila_aviso.put(("mostrar", texto))


def esconder_aviso():
    _fila_aviso.put(("esconder", ""))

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


def processar_comando_voz(texto):
    """Interpreta um comando já transcrito pela voz e executa."""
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

        tocar_bip(300, 0.25)
        print(f"    -> [AVISO] Comando ignorado: '{texto}'")

    except Exception as e:
        print(f"[ERRO]: {e}")


def ouvir_e_processar():
    print("\n[1] Atalho acionado!")
    reconhecedor = sr.Recognizer()
    taxa_amostragem = 16000

    try:
        mostrar_aviso("Ouvindo...")
        tocar_bip(880, 0.15)
        print("[2] Ouvindo...")
        try:
            gravacao = gravar_ate_silencio(taxa_amostragem=taxa_amostragem)
        finally:
            esconder_aviso()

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


# =====================================================================================================================
# Leitura em voz alta do que o Oswaldo manda para o dono (Ctrl+F8 / !falar)
#
# Usa a voz SAPI do próprio Windows (System.Speech, via PowerShell): sem internet, sem pip e sem chave. Precisa de uma voz
# em português do Brasil instalada (Configurações > Hora e idioma > Fala; no Windows em português costuma vir a "Maria").
# Liga e desliga com Ctrl+F8 (main.pyw) ou `!falar` no Discord, e o estado fica salvo em config/voz_saida.json.
# =====================================================================================================================


TTS_ARQUIVO_ESTADO = os.path.join(PASTA_CONFIG, "voz_saida.json")
TTS_VOZ = ""              # nome exato de uma voz instalada (ex.: "Microsoft Maria Desktop"); vazio = procura uma pt-BR
TTS_VELOCIDADE = 1        # -10 (lento) a 10 (rápido)
TTS_VOLUME = 100          # 0 a 100
TTS_MAX_CHARS = 700       # mensagens maiores são lidas só até aqui (no fim de uma frase); o resto fica no chat
TTS_FILA_MAX = 5          # se acumular mais que isso, as mais antigas são descartadas (não fica lendo coisa velha)
# mensagens que NÃO são lidas: andamento do objetivo (uma por passo seria insuportável), avisos de status e eco do próprio liga/desliga
TTS_IGNORAR = [
    r"^\s*✅ \*\*Oswaldo iniciado",
    r"^\s*🎯 \*\*Passo",
    r"^\s*🔎 ",
    r"^\s*🔊 Leitura em voz alta",
    r"^\s*🔇 Leitura em voz alta",
]

_tts_lock = threading.RLock()
_tts_fila = queue.Queue()
_tts_geracao = 0              # sobe a cada parar(): o que estava na fila com número antigo é descartado
_tts_proc = None
_tts_ativo = None             # None = ainda não leu o arquivo
_tts_trabalhador = None

_TTS_SCRIPT_PS = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet, [System.Speech.Synthesis.VoiceAge]::NotSet, 0, "
    "[System.Globalization.CultureInfo]::GetCultureInfo('pt-BR')) } catch {}; "
    "if ($env:OSWALDO_TTS_VOZ) { try { $s.SelectVoice($env:OSWALDO_TTS_VOZ) } catch {} }; "
    "$s.Rate = [int]$env:OSWALDO_TTS_RATE; $s.Volume = [int]$env:OSWALDO_TTS_VOL; "
    "$s.Speak($env:OSWALDO_TTS_TEXTO)"
)

_TTS_RE_BLOCO = re.compile(r"```.*?```", re.DOTALL)
_TTS_RE_URL = re.compile(r"<?https?://\S+>?")
_TTS_RE_MENCAO = re.compile(r"<[@#!&][^>]*>|<a?:\w+:\d+>")        # menções e emojis personalizados do Discord
_TTS_RE_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
_TTS_RE_MARCAS = re.compile(r"[*_~`>|]+")
_TTS_RE_FIM_FRASE = re.compile(r"[.!?:;,]$")


# ---------------------------------------------------------------- estado ligado/desligado
def tts_ativo():
    global _tts_ativo
    with _tts_lock:
        if _tts_ativo is None:
            try:
                with open(TTS_ARQUIVO_ESTADO, "r", encoding="utf-8") as f:
                    _tts_ativo = bool(json.load(f).get("ativo", False))
            except Exception:
                _tts_ativo = False
        return _tts_ativo


def tts_definir(ativo):
    """Liga/desliga e guarda a escolha. Desligar corta na hora o que está sendo lido."""
    global _tts_ativo
    with _tts_lock:
        _tts_ativo = bool(ativo)
        try:
            os.makedirs(os.path.dirname(TTS_ARQUIVO_ESTADO), exist_ok=True)
            with open(TTS_ARQUIVO_ESTADO, "w", encoding="utf-8") as f:
                json.dump({"ativo": _tts_ativo}, f)
        except Exception as e:
            print(f"[AVISO Voz] não consegui salvar o estado: {e}")
    if not ativo:
        tts_parar()
    return bool(ativo)


def tts_alternar():
    return tts_definir(not tts_ativo())


def tts_comando_falar(argumento=None):
    """Texto de resposta do `!falar` (sem argumento alterna; aceita on/off, ligar/desligar, ativar/desativar)."""
    arg = (argumento or "").strip().lower()
    if arg in ("on", "ligar", "ativar"):
        ligou = tts_definir(True)
    elif arg in ("off", "desligar", "desativar"):
        ligou = tts_definir(False)
    else:
        ligou = tts_alternar()
    if ligou:
        tts_falar("Leitura em voz alta ligada.", forcar=True)
        return "🔊 Leitura em voz alta **ligada**. Para desligar: `!falar` ou Ctrl+F8."
    return "🔇 Leitura em voz alta **desligada**."


# ---------------------------------------------------------------- texto
def tts_preparar(texto):
    """Texto de chat -> texto para falar (sem markdown, links, menções nem emojis). '' se não é para ler."""
    texto = str(texto or "")
    if any(re.search(p, texto) for p in TTS_IGNORAR):
        return ""
    texto = _TTS_RE_BLOCO.sub(" ", texto)
    texto = _TTS_RE_URL.sub(" ", texto)
    texto = _TTS_RE_MENCAO.sub(" ", texto)
    texto = _TTS_RE_EMOJI.sub("", texto)
    texto = texto.replace("—", ", ").replace("·", ", ").replace("•", " ")
    linhas = []
    for linha in texto.splitlines():
        linha = re.sub(r"^\s*#+\s*", "", linha)
        linha = re.sub(r"^\s*[-*]\s+", "", linha)
        linha = _TTS_RE_MARCAS.sub("", linha)
        linha = re.sub(r"\s+", " ", linha).strip(" ,")
        if linha:
            linhas.append(linha)
    falado = ""
    for linha in linhas:
        falado += linha if not falado else (" " if _TTS_RE_FIM_FRASE.search(falado) else ". ") + linha
    falado = re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s+", " ", falado)).strip()     # sem espaço antes da pontuação
    if sum(c.isalnum() for c in falado) < 2:
        return ""
    if len(falado) > TTS_MAX_CHARS:
        corte = falado[:TTS_MAX_CHARS]
        fim = max(corte.rfind(". "), corte.rfind("! "), corte.rfind("? "))
        corte = corte[:fim + 1] if fim > TTS_MAX_CHARS // 3 else corte.rsplit(" ", 1)[0]
        falado = corte.rstrip(" ,;:") + ". O resto está no chat."
    return falado


# ---------------------------------------------------------------- fala
def _tts_falar_agora(texto, geracao=None):
    """Fala `texto` e só volta quando termina (ou quando parar() mata o processo)."""
    global _tts_proc
    env = dict(os.environ, OSWALDO_TTS_TEXTO=texto, OSWALDO_TTS_VOZ=TTS_VOZ,
               OSWALDO_TTS_RATE=str(int(TTS_VELOCIDADE)), OSWALDO_TTS_VOL=str(int(TTS_VOLUME)))
    flags = 0x08000000 if os.name == "nt" else 0            # CREATE_NO_WINDOW
    with _tts_lock:
        if geracao is not None and geracao != _tts_geracao:
            return                                          # parar() foi chamado entre pegar da fila e começar
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TTS_SCRIPT_PS],
            env=env, creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _tts_proc = proc
    proc.wait()
    with _tts_lock:
        if _tts_proc is proc:
            _tts_proc = None


def _tts_loop_trabalhador():
    while True:
        geracao, texto, forcar = _tts_fila.get()
        if geracao != _tts_geracao or not (forcar or tts_ativo()):
            continue
        try:
            _tts_falar_agora(texto, geracao)
        except Exception as e:
            print(f"[ERRO Voz] {e}")


def tts_falar(texto, forcar=False):
    """Põe `texto` na fila de leitura. Só fala se a leitura estiver ligada (ou forcar=True). Devolve True se enfileirou."""
    global _tts_trabalhador
    if not (forcar or tts_ativo()):
        return False
    falado = tts_preparar(texto)
    if not falado:
        return False
    with _tts_lock:
        while _tts_fila.qsize() >= TTS_FILA_MAX:
            try:
                _tts_fila.get_nowait()
            except queue.Empty:
                break
        _tts_fila.put((_tts_geracao, falado, forcar))
        if _tts_trabalhador is None or not _tts_trabalhador.is_alive():
            _tts_trabalhador = threading.Thread(target=_tts_loop_trabalhador, daemon=True)
            _tts_trabalhador.start()
    return True


def tts_parar():
    """Corta o que está sendo lido e esvazia a fila (não desliga a leitura)."""
    global _tts_geracao
    with _tts_lock:
        _tts_geracao += 1
        while True:
            try:
                _tts_fila.get_nowait()
            except queue.Empty:
                break
        if _tts_proc is not None and _tts_proc.poll() is None:
            try:
                _tts_proc.kill()
            except Exception:
                pass