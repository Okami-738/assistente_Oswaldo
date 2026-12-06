import hashlib
import io
import re
import threading
import time

# Ordem desejada: tenta o 3.1 primeiro e cai para o 3.5 se ele estiver indisponível/esgotado.
MODELOS_MONITOR = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]

MAX_MONITORES = 3
INTERVALO_MIN, INTERVALO_MAX = 15, 300      # segundos entre capturas
LIMITE_MIN_PADRAO, LIMITE_MIN_MAX = 60, 240  # minutos até desistir
MAX_CHAMADAS = 120                           # teto de chamadas ao Gemini por monitoramento
MAX_FALHAS_IA = 5                            # falhas seguidas do Gemini antes de desistir
LARGURA_IMAGEM = 1280

_monitores = {}
_lock = threading.Lock()
_proximo_id = 1

PROMPT_SISTEMA = (
    "Você confere capturas de tela de um PC Windows para dizer se uma tarefa já terminou. "
    "Seja literal e conservador: só responda CONCLUIDO com evidência clara visível na tela. "
    "Responda SEMPRE exatamente neste formato, em 3 linhas, sem mais nada:\n"
    "STATUS: CONCLUIDO | EM_ANDAMENTO | ERRO | INCERTO\n"
    "PROGRESSO: número de 0 a 100, ou ?\n"
    "MOTIVO: uma frase curta em português dizendo o que você viu"
)


def _prompt(objetivo):
    return (
        f"Objetivo monitorado: {objetivo}\n\n"
        "CONCLUIDO = o objetivo claramente terminou (aviso de concluído/completo, botão como "
        "'Abrir arquivo' ou 'Mostrar na pasta', barra em 100%, indicador de carregamento sumiu, "
        "página totalmente carregada).\n"
        "EM_ANDAMENTO = ainda baixando, instalando ou carregando.\n"
        "ERRO = falhou, foi cancelado/interrompido ou apareceu mensagem de erro.\n"
        "INCERTO = não dá para ver o objetivo na tela (janela minimizada, coberta ou em outro "
        "monitor) ou a imagem não permite concluir.\n\n"
        "Olhe a captura e responda no formato combinado."
    )


def _interpretar(texto):
    status = re.search(r"STATUS:\s*(CONCLUIDO|CONCLUÍDO|EM_ANDAMENTO|ERRO|INCERTO)", texto, re.I)
    prog = re.search(r"PROGRESSO:\s*(\d{1,3})", texto, re.I)
    motivo = re.search(r"MOTIVO:\s*(.+)", texto, re.I)

    st = status.group(1).upper().replace("Í", "I") if status else "INCERTO"
    progresso = min(int(prog.group(1)), 100) if prog else None
    return st, progresso, (motivo.group(1).strip() if motivo else "")


def _avisar(texto, bips=3):
    try:
        from discord_bot import enviar_pv
        enviar_pv(texto)
    except Exception as e:
        print(f"[ERRO Monitor PV]: {e}")
    try:
        from voz import tocar_bip
        for freq in (700, 900, 1100)[:bips]:
            tocar_bip(freq, 0.12)
    except Exception as e:
        print(f"[ERRO Monitor bip]: {e}")


def _loop_monitor(mid):
    from PIL import Image
    from acoes.captura import acao_capturar_telas, _para_jpeg
    from acoes.cerebro import descrever_imagem_gemini

    m = _monitores[mid]
    objetivo = m["objetivo"]
    prompt = _prompt(objetivo)
    espera = m["intervalo"]
    ultimo_hash = None
    ultimo_veredito = None
    anterior = None            # (progresso, instante) da última leitura nova
    falhas_ia = 0
    falhas_captura = 0
    primeira = True

    try:
        while True:
            if not primeira and m["parar"].wait(espera):
                return
            primeira = False

            if time.time() > m["expira"]:
                _avisar(f"⏱️ Parei de acompanhar **{objetivo}**: passou de {m['limite_min']} min sem terminar.", bips=1)
                return
            if m["chamadas"] >= MAX_CHAMADAS:
                _avisar(f"⏱️ Parei de acompanhar **{objetivo}**: atingi o limite de checagens.", bips=1)
                return

            try:
                png = acao_capturar_telas(m["tela"])[0][1]
                falhas_captura = 0
            except Exception as e:
                falhas_captura += 1
                print(f"[AVISO Monitor #{mid}] captura falhou: {e}")
                if falhas_captura >= 5:
                    _avisar(f"⚠️ Parei de acompanhar **{objetivo}**: não consegui capturar a tela.", bips=1)
                    return
                espera = m["intervalo"]
                continue

            h = hashlib.md5(png).hexdigest()
            if h == ultimo_hash and ultimo_veredito is not None:
                # tela idêntica pixel a pixel: o veredito não muda, poupa a cota do Gemini
                status, prog, motivo = ultimo_veredito
            else:
                jpeg = _para_jpeg(Image.open(io.BytesIO(png)), largura_max=LARGURA_IMAGEM)
                texto, origem = descrever_imagem_gemini(
                    jpeg, prompt, max_tokens=600,
                    prompt_sistema=PROMPT_SISTEMA, modelos=MODELOS_MONITOR,
                )
                m["chamadas"] += 1
                if not texto:
                    falhas_ia += 1
                    print(f"[AVISO Monitor #{mid}] Gemini indisponível ({falhas_ia}/{MAX_FALHAS_IA})")
                    if falhas_ia >= MAX_FALHAS_IA:
                        _avisar(f"⚠️ Parei de acompanhar **{objetivo}**: o Gemini ficou indisponível.", bips=1)
                        return
                    espera = min(m["intervalo"] * 2, INTERVALO_MAX)
                    continue
                falhas_ia = 0
                status, prog, motivo = _interpretar(texto)
                ultimo_hash, ultimo_veredito = h, (status, prog, motivo)
                print(f"[Monitor #{mid}] {status} {prog if prog is not None else '?'}% via {origem} | {motivo}")

            if status == "CONCLUIDO":
                _avisar(f"✅ **Terminou:** {objetivo}\n{motivo}".strip())
                return
            if status == "ERRO":
                _avisar(f"⚠️ **Problema em:** {objetivo}\n{motivo}".strip())
                return

            if status == "INCERTO":
                with _lock:
                    m["confirmacao"] = None
                    m["aguardando_confirmacao"] = True
                    m["evento_resposta"].clear()                
                _avisar(
                    f"⚠️Não consegui ver **{objetivo}** no monitor {m['tela']}.\n"
                    f"> {motivo or 'sem detalhes'}\n"
                    f"Devo continuar? Responda **s** ou **n** ",
                    bips=1,
                )
                m["evento_resposta"].wait(25)
                with _lock:
                    m["aguardando_confirmacao"] = False
                if m["parar"].is_set():
                    return
                elif m["confirmacao"] is True:
                    pass
                else:
                    _avisar(f"⚠️ Parei de acompanhar **{objetivo}**: não consegui ver no monitor {m['tela']}.", bips=1)
                    return
                espera = m["intervalo"]
                continue

            pct = f" **{prog}%**" if prog is not None else ""
            _avisar(f"👀 Acompanhando **{objetivo}**:{pct} {motivo}", bips=0)
            espera = m["intervalo"]
            if prog is not None:
                agora = time.time()
                if anterior is None or prog != anterior[0]:
                    if anterior is not None and prog > anterior[0] and agora > anterior[1]:
                        taxa = (prog - anterior[0]) / (agora - anterior[1])   # % por segundo
                        restante = (100 - prog) / taxa
                        espera = max(m["intervalo"], min(restante * 0.5, 180))
                    anterior = (prog, agora)
                if prog >= 90:
                    espera = max(INTERVALO_MIN, m["intervalo"] // 2)
    except Exception as e:
        print(f"[ERRO Monitor #{mid}]: {e}")
        _avisar(f"⚠️ O acompanhamento de **{objetivo}** parou por um erro: `{e}`", bips=1)
    finally:
        with _lock:
            _monitores.pop(mid, None)


def acao_monitorar_tela(objetivo, monitor=1, intervalo=45, limite_min=LIMITE_MIN_PADRAO):
    global _proximo_id
    from acoes.captura import acao_capturar_telas

    objetivo = (objetivo or "").strip()
    if not objetivo:
        return "⚠️ Me diz o que eu devo acompanhar (ex.: 'o download do arquivo X')."

    try:
        monitor = int(monitor)
        intervalo = max(INTERVALO_MIN, min(INTERVALO_MAX, int(intervalo)))
        limite_min = max(1, min(LIMITE_MIN_MAX, int(limite_min)))
    except (TypeError, ValueError):
        return "⚠️ Valores inválidos para monitor, intervalo ou limite."

    try:
        acao_capturar_telas(monitor)    # só para validar o número do monitor
    except ValueError as e:
        return f"⚠️ {e}"
    except Exception as e:
        return f"⚠️ Não consegui acessar a tela: `{e}`"

    with _lock:
        if len(_monitores) >= MAX_MONITORES:
            return f"⚠️ Já tenho {MAX_MONITORES} acompanhamentos ativos. Cancele um antes de pedir outro."
        mid = _proximo_id
        _proximo_id += 1
        _monitores[mid] = {
            "objetivo": objetivo,
            "tela": monitor,
            "intervalo": intervalo,
            "limite_min": limite_min,
            "expira": time.time() + limite_min * 60,
            "chamadas": 0,
            "parar": threading.Event(),
            "aguardando_confirmacao": False,
            "confirmacao": None,
            "evento_resposta": threading.Event(),

        }

    threading.Thread(target=_loop_monitor, args=(mid,), daemon=True).start()
    return (
        f"👀 Acompanhando **{objetivo}** (#{mid}, {monitor}° tela). "
    )


def acao_cancelar_monitoramento(id_monitor=None):
    with _lock:
        if id_monitor is None:
            alvos = dict(_monitores)
        else:
            alvos = {k: v for k, v in _monitores.items() if k == id_monitor}

    if not alvos:
        if id_monitor is not None:
            return f"Não encontrei o acompanhamento #{id_monitor}."
        return "Não há nenhum acompanhamento ativo."

    for m in alvos.values():
        m["parar"].set()
        m["evento_resposta"].set()
    nomes = ", ".join(f"#{k} {v['objetivo']}" for k, v in alvos.items())
    return f"🛑 Cancelei: {nomes}."


def tem_monitor_aguardando():
    with _lock:
        return any(m["aguardando_confirmacao"] for m in _monitores.values())

def responder_confirmacao_monitor(aceitou):
    with _lock:
        for m in _monitores.values():
            if m["aguardando_confirmacao"]:
                m["confirmacao"] = aceitou
                m["aguardando_confirmacao"] = False
                m["evento_resposta"].set()
                break