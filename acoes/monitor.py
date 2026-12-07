import hashlib
import io
import re
import threading
import time
import unicodedata
import difflib
import estado

# Ordem desejada: tenta o 3.1 primeiro e cai para o 3.5 se ele estiver indisponível/esgotado.
MODELOS_MONITOR = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]

MAX_MONITORES = 3
INTERVALO_MIN, INTERVALO_MAX = 15, 300      # segundos entre capturas
LIMITE_MIN_PADRAO, LIMITE_MIN_MAX = 60, 240  # minutos até desistir
MAX_CHAMADAS = 120                           # teto de chamadas ao Gemini por monitoramento
MAX_FALHAS_IA = 5                            # falhas seguidas do Gemini antes de desistir
LARGURA_IMAGEM = 1280

INTERVALO_MUDANCA_PADRAO = 3      # segundos entre checagens locais (sem Gemini)
INTERVALO_MUDANCA_MAX = 30
GAP_GEMINI = 6                    # mínimo de segundos entre duas leituras do Gemini
MUDANCA_LIMIAR = 5                # sensibilidade local (menor = mais sensível)
MAX_CHAMADAS_MUDANCA = 600        # teto de leituras do Gemini por vigia
GAP_CONFIRMACAO = 2               # espera antes de reler para confirmar uma mudança parecida
SIMILARIDADE_CONFIRMAR = 0.6      # acima disso a mudança é "parecida" e precisa de confirmação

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

PROMPT_SISTEMA_MUDANCA = (
    "Você lê capturas de tela de um PC Windows e informa o estado atual de uma coisa específica. "
    "Responda SEMPRE exatamente em 2 linhas, sem mais nada:\n"
    "VISIVEL: SIM | NAO\n"
    "ESTADO: valor curto e objetivo do que foi pedido (número, nome, situação). "
    "Use sempre o formato mais curto e padronizado possível (ex.: 'R$ 249,90', '3 pessoas', 'Online'), "
    "nunca frases longas, para que leituras iguais saiam escritas igual. Se não estiver visível: ESTADO: -"
)


def _norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _ler_estado(texto):
    vis = re.search(r"VISIVEL:\s*(SIM|NAO|NÃO)", texto, re.I)
    est = re.search(r"ESTADO:\s*(.+)", texto, re.I)
    visivel = bool(vis and vis.group(1).upper() == "SIM" and est and est.group(1).strip() not in ("-", ""))
    return visivel, (est.group(1).strip() if est else "")


def _miniatura(png):
    from PIL import Image
    return Image.open(io.BytesIO(png)).convert("L").resize((160, 90), Image.BILINEAR)


def _mudou_local(ref, atual):
    """True se algum bloco da tela (grade 16x9) mudou além do limiar em relação à última leitura."""
    from PIL import Image, ImageChops
    if ref is None:
        return True
    dif = ImageChops.difference(ref, atual).resize((16, 9), Image.BOX)
    return dif.getextrema()[1] > MUDANCA_LIMIAR


def _loop_mudanca(mid):
    from PIL import Image
    from acoes.captura import acao_capturar_telas, _para_jpeg
    from acoes.cerebro import descrever_imagem_gemini

    m = _monitores[mid]
    objetivo = m["objetivo"]
    prompt = f"O que vigiar: {objetivo}\n\nLeia na tela o estado atual disso e responda no formato combinado."
    base = base_n = pend_n = ref = None
    ultima_leitura = 0.0
    falhas_ia = falhas_captura = sem_ver = 0
    primeira = True

    try:
        while True:
            if not primeira and m["parar"].wait(m["intervalo"]):
                return
            primeira = False

            if time.time() > m["expira"]:
                _avisar(f"⏱️ Parei de vigiar **{objetivo}**: passou de {m['limite_min']} min.", bips=1)
                return
            if m["chamadas"] >= MAX_CHAMADAS_MUDANCA:
                _avisar(f"⏱️ Parei de vigiar **{objetivo}**: atingi o limite de leituras.", bips=1)
                return

            try:
                png = _capturar_alvo(m)
                if png is None:                       # janela minimizada: espera ela voltar
                    continue
                falhas_captura = 0
            except JanelaFechada:
                _avisar(f"🪟 A janela de **{objetivo}** foi fechada. Parei de vigiar.", bips=1)
                return
            except Exception as e:
                falhas_captura += 1
                print(f"[AVISO Monitor #{mid}] captura falhou: {e}")
                if falhas_captura >= 5:
                    _avisar(f"⚠️ Parei de vigiar **{objetivo}**: não consegui capturar a tela.", bips=1)
                    return
                continue

            mini = _miniatura(png)
            if pend_n is None and not _mudou_local(ref, mini):
                continue                                   # tela igual à última leitura: não gasta Gemini
            gap = GAP_CONFIRMACAO if pend_n is not None else GAP_GEMINI
            if time.time() - ultima_leitura < gap:
                continue                                   # mudou, mas espera o intervalo mínimo entre leituras

            ultima_leitura = time.time()
            jpeg = _para_jpeg(Image.open(io.BytesIO(png)), largura_max=LARGURA_IMAGEM)
            texto, origem = descrever_imagem_gemini(
                jpeg, prompt, max_tokens=600,
                prompt_sistema=PROMPT_SISTEMA_MUDANCA, modelos=MODELOS_MONITOR,
            )
            m["chamadas"] += 1
            if not texto:
                falhas_ia += 1
                if falhas_ia >= MAX_FALHAS_IA:
                    _avisar(f"⚠️ Parei de vigiar **{objetivo}**: o Gemini ficou indisponível.", bips=1)
                    return
                ultima_leitura = time.time() + 10          # recua um pouco antes de tentar de novo
                continue
            falhas_ia = 0
            ref = mini                                     # esta é a nova referência local

            visivel, estado_txt = _ler_estado(texto)
            print(f"[Monitor #{mid}] mudança | visível={visivel} | {estado_txt} via {origem}")
            if not visivel:
                sem_ver += 1
                if sem_ver >= 6:
                    _avisar(f"⚠️ Parei de vigiar **{objetivo}**: não estou conseguindo ver na tela.", bips=1)
                    return
                continue
            sem_ver = 0

            n = _norm(estado_txt)
            if base_n is None:                             # primeira leitura = referência
                base, base_n = estado_txt, n
                _avisar(f"👀 Vigiando **{objetivo}**. Agora: **{estado_txt}**", bips=0)
                continue
            if n == base_n:
                pend_n = None
                continue

            parecido = difflib.SequenceMatcher(None, base_n, n).ratio() >= SIMILARIDADE_CONFIRMAR
            if parecido and pend_n != n:                   # diferença pequena: confirma na próxima leitura
                pend_n = n
                continue

            _avisar(f"🔔 **Mudou:** {objetivo}\n{base} ➜ **{estado_txt}**")
            if not m["continuar"]:
                return
            base, base_n, pend_n = estado_txt, n, None
    except Exception as e:
        print(f"[ERRO Monitor #{mid}]: {e}")
        _avisar(f"⚠️ A vigia de **{objetivo}** parou por um erro: `{e}`", bips=1)
    finally:
        with _lock:
            _monitores.pop(mid, None)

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


class JanelaFechada(Exception):
    pass

def _capturar_alvo(m):
    """PNG do que está sendo vigiado: a janela fixada (se houver) ou o monitor.
    Devolve None se a janela estiver minimizada."""
    from acoes.captura import acao_capturar_telas, capturar_janela_hwnd, janela_existe
    if m.get("hwnd"):
        if not janela_existe(m["hwnd"]):
            raise JanelaFechada()
        return capturar_janela_hwnd(m["hwnd"])
    return acao_capturar_telas(m["tela"])[0][1]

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
                png = _capturar_alvo(m)
                if png is None:                       # janela minimizada: espera ela voltar
                    espera = m["intervalo"]
                    continue
                falhas_captura = 0
            except JanelaFechada:
                _avisar(f"🪟 A janela de **{objetivo}** foi fechada. Parei de acompanhar.", bips=1)
                return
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

                def _decidir(aceitou, m=m):
                    with _lock:
                        if m["aguardando_confirmacao"]:
                            m["confirmacao"] = aceitou
                            m["aguardando_confirmacao"] = False
                            m["evento_resposta"].set()
                    return "certo! continuarei tentando" if aceitou else "⚠️ Cancelando monitoramento..."

                token = estado.registrar_autorizacao(_decidir)
                _avisar(
                    f"⚠️Não consegui ver **{objetivo}** no monitor {m['tela']}.\n"
                    f"> {motivo or 'sem detalhes'}\n"
                    f"Devo continuar? Responda **s** ou **n** (ou Numpad+ + PgUp / PgDn)",
                    bips=1,
                )
                m["evento_resposta"].wait(25)
                estado.remover_autorizacao(token)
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


def acao_monitorar_tela(objetivo, monitor=1, intervalo=None, limite_min=LIMITE_MIN_PADRAO,
                        modo="conclusao", continuar=False):
    global _proximo_id
    from acoes.captura import acao_capturar_telas, _janela_em_foco, capturar_janela_hwnd   # NOVO

    objetivo = (objetivo or "").strip()
    if not objetivo:
        return "⚠️ Me diz o que eu devo acompanhar (ex.: 'o download do arquivo X')."

    modo = "mudanca" if str(modo).lower().startswith("mud") else "conclusao"

    try:
        monitor = int(monitor)
        if intervalo is None:
            intervalo = INTERVALO_MUDANCA_PADRAO if modo == "mudanca" else 45
        if modo == "mudanca":
            intervalo = max(1, min(INTERVALO_MUDANCA_MAX, int(intervalo)))
        else:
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

    # fixa a janela que está em foco agora; se não der, cai para o monitor
    hwnd, titulo_janela = None, ""
    try:
        hwnd, titulo_janela = _janela_em_foco()
        if capturar_janela_hwnd(hwnd) is None:
            raise RuntimeError("janela minimizada")
    except Exception as e:
        print(f"[Monitor] não consegui fixar a janela em foco ({e}); vou usar o monitor {monitor}")
        hwnd, titulo_janela = None, ""

    with _lock:
        if len(_monitores) >= MAX_MONITORES:
            return f"⚠️ Já tenho {MAX_MONITORES} acompanhamentos ativos. Cancele um antes de pedir outro."
        mid = _proximo_id
        _proximo_id += 1
        _monitores[mid] = {
            "objetivo": objetivo,
            "tela": monitor,
            "hwnd": hwnd,                          # NOVO
            "titulo_janela": titulo_janela,        # NOVO
            "intervalo": intervalo,
            "limite_min": limite_min,
            "expira": time.time() + limite_min * 60,
            "chamadas": 0,
            "parar": threading.Event(),
            "aguardando_confirmacao": False,
            "confirmacao": None,
            "evento_resposta": threading.Event(),
            "modo": modo,
            "continuar": bool(continuar),
        }

    alvo = _loop_mudanca if modo == "mudanca" else _loop_monitor
    threading.Thread(target=alvo, args=(mid,), daemon=True).start()

    onde = f"janela **{titulo_janela[:60]}**" if hwnd else f"{monitor}° tela"          # NOVO
    if modo == "mudanca":
        return f"👀 Vigiando mudanças em **{objetivo}** (#{mid}, {onde})."
    return (
        f"👀 Acompanhando **{objetivo}** (#{mid}, {onde}). "
    )

    alvo = _loop_mudanca if modo == "mudanca" else _loop_monitor
    threading.Thread(target=alvo, args=(mid,), daemon=True).start()

    if modo == "mudanca":
        return f"👀 Vigiando mudanças em **{objetivo}** (#{mid}, {monitor}° tela)."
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