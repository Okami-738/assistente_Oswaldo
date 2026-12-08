import hashlib
import io
import os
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


def _mudou_local(ref, atual, limiar=None):
    """True se algum bloco da tela (grade 16x9) mudou além do limiar em relação à última leitura."""
    from PIL import Image, ImageChops
    if ref is None:
        return True
    dif = ImageChops.difference(ref, atual).resize((16, 9), Image.BOX)
    return dif.getextrema()[1] > (MUDANCA_LIMIAR if limiar is None else limiar)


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
                    f"Devo continuar? Responda **s** ou **n** (ou Ctrl+PgUp / Ctrl+PgDn)",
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


# ===================== Agente de objetivos ("oswaldo objetivo, ...") =====================
# Roda em segundo plano: tira print -> o Gemini decide UMA ação (clicar, digitar, esperar, focar janela...) ->
# executa -> confere no passo seguinte (print + lista real de janelas) -> repete até concluir, falhar,
# estourar o limite ou ser cancelado.
MODELOS_OBJETIVO = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
OBJETIVO_MONITOR = 1                  # tela que ele vê no começo (depois acompanha a janela que ele foca/move)
OBJETIVO_MAX_PASSOS = 30
OBJETIVO_LIMITE_MIN = 8               # minutos
OBJETIVO_PAUSA = 1.5                  # segundos para a tela reagir depois de cada ação
OBJETIVO_ESPERA_ABRIR = 3             # segundos de espera depois de abrir um link
OBJETIVO_ESPERA_JANELA_NOVA = 10      # segundos esperando uma janela nova aparecer depois de abrir um programa
OBJETIVO_LIMIAR_TELA = 1.5            # sensibilidade para "a tela mudou" (menor = mais sensível; o do monitor é 5)
OBJETIVO_TOLERANCIA_MOUSE = 80        # px: mouse mais longe que isso de onde ele deixou = você assumiu o controle
OBJETIVO_PEDIR_AUTORIZACAO = True     # ações sensíveis pedem s/n (chat ou Ctrl+PgUp / Ctrl+PgDn)
OBJETIVO_ESPERA_AUTORIZACAO = 45      # segundos; sem resposta, a ação NÃO é feita

_ACOES_JANELA = {
    "focar_janela": "focar", "mover_janela": "mover", "maximizar_janela": "maximizar",
    "minimizar_janela": "minimizar", "restaurar_janela": "restaurar",
}
_ACOES_OBJETIVO = {
    "clicar", "duplo_clique", "clique_direito", "digitar", "tecla", "rolar",
    "esperar", "abrir_programa", "abrir_link", "concluir", "falhar", *_ACOES_JANELA,
}
_ACOES_QUE_MEXEM = {"clicar", "duplo_clique", "clique_direito", "digitar", "tecla", "rolar"}
_SENSIVEL = re.compile(
    r"\b(?:compr\w+|pag(?:ar|amento\w*|o)|finalizar|assin\w+|exclu\w+|delet\w+|apag\w+|remov\w+|desinstal\w+|"
    r"senha|cart[aã]o|pix|cvv)\b|alt\s*\+\s*f4|ctrl\s*\+\s*shift\s*\+\s*del\w*",
    re.IGNORECASE,
)

PROMPT_SISTEMA_OBJETIVO = (
    "Você controla o PC Windows do dono para cumprir um OBJETIVO, um passo por vez. A cada passo você recebe a captura "
    "de UMA tela e a lista real das janelas abertas.\n"
    "Responda SOMENTE com um JSON, sem markdown, neste formato (campos que não se aplicam podem ser omitidos):\n"
    '{"pensamento": "o que você vê e por que escolheu esta ação (1 frase)", '
    '"acao": "clicar | duplo_clique | clique_direito | digitar | tecla | rolar | esperar | abrir_programa | abrir_link | '
    'focar_janela | mover_janela | maximizar_janela | minimizar_janela | restaurar_janela | concluir | falhar", '
    '"alvo": "descrição curta do elemento", "box_2d": [ymin, xmin, ymax, xmax], "texto": "...", "tela": 1, '
    '"direcao": "cima | baixo", "segundos": 3, "sensivel": false, "resumo": "..."}\n'
    "Regras:\n"
    "- Uma ação por resposta.\n"
    "- box_2d: coordenadas normalizadas de 0 a 1000, só para clicar/duplo_clique/clique_direito/rolar, "
    "envolvendo apenas o elemento (botão, campo, item de lista).\n"
    "- digitar: o texto vai em \"texto\" (clique antes no campo, se preciso). O que você digita vai para a janela EM FOCO: "
    "confira na lista qual está em foco. tecla: a combinação vai em \"texto\" com nomes em inglês "
    "(enter, esc, tab, ctrl+l, alt+tab, pagedown, f5). "
    "abrir_programa: o nome vai em \"texto\", escolhido entre os programas conhecidos. abrir_link: a URL em \"texto\".\n"
    "- JANELAS: a lista mostra o que existe de verdade e em que tela cada janela está. Se o programa que você precisa já está "
    "na lista, NÃO abra de novo: use focar_janela. Se a janela está em outra tela, minimizada ou escondida atrás de outra, use "
    "focar_janela, ou mover_janela para trazê-la para a tela que você está vendo. Nessas ações o trecho do título (ou do nome "
    "do programa) vai em \"texto\"; mover_janela também precisa de \"tela\" (número). Depois de focar/mover, você passa a "
    "ver a tela onde a janela ficou.\n"
    "- abrir_programa / abrir_link: use UMA vez para cada programa/link. O resultado diz se uma janela nova apareceu; "
    "se não apareceu, olhe a lista antes de pensar em abrir de novo (o programa pode já estar aberto, só escondido).\n"
    "- esperar: use quando algo estiver carregando; \"segundos\" de 1 a 20.\n"
    "- Antes de agir, confira se a ação anterior deu certo. Se não deu, tente outro caminho; nunca repita uma ação que não funcionou.\n"
    "- sensivel: true se a ação comprar, pagar, enviar mensagem ou dados, apagar/remover/desinstalar algo, "
    "instalar programa, digitar senha ou dado pessoal, ou confirmar algo irreversível.\n"
    "- concluir: só quando a captura MOSTRA que o objetivo foi cumprido; \"resumo\" diz o resultado. "
    "falhar: se for impossível ou estiver travado (botão não existe, sem permissão...); \"resumo\" explica o motivo.\n"
    "- Nunca invente elementos que não estão visíveis na captura nem na lista de janelas."
)

_objetivo = {"ativo": False, "texto": "", "parar": threading.Event()}
_obj_lock = threading.Lock()


def objetivo_em_andamento():
    return _objetivo["ativo"]


def _enviar_imagem_dono(dados, nome, texto):
    import asyncio
    from acoes.captura import _enviar_imagem_pv
    if not estado.BOT_LOOP:
        _avisar(texto, bips=0)
        return
    try:
        asyncio.run_coroutine_threadsafe(_enviar_imagem_pv(dados, nome, texto), estado.BOT_LOOP).result(timeout=20)
    except Exception as e:
        print(f"[ERRO Objetivo imagem]: {e}")
        _avisar(texto, bips=0)


def _imagem_com_caixa(png, box):
    """JPEG da captura com um retângulo vermelho onde o agente quer agir."""
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(png)).convert("RGB")
    W, H = img.size
    try:
        y0, x0, y1, x1 = [max(0.0, min(1000.0, float(v))) for v in box]
        ImageDraw.Draw(img).rectangle(
            [x0 * W / 1000, y0 * H / 1000, x1 * W / 1000, y1 * H / 1000],
            outline=(255, 40, 40), width=max(3, H // 250),
        )
    except (TypeError, ValueError):
        pass
    saida = io.BytesIO()
    img.save(saida, format="JPEG", quality=85)
    return saida.getvalue()


def _autorizar_acao(descricao, png, box):
    """Pede s/n ao dono (chat ou atalho). Sem resposta = não autoriza."""
    parar = _objetivo["parar"]
    evento, resposta = threading.Event(), {"ok": False}

    def _decidir(aceitou):
        resposta["ok"] = aceitou
        evento.set()
        return "✅ Autorizado, seguindo." if aceitou else "❌ Negado, vou tentar outro caminho."

    token = estado.registrar_autorizacao(_decidir)
    try:
        _enviar_imagem_dono(
            _imagem_com_caixa(png, box), "objetivo.jpg",
            f"🎯 **Ação sensível:** {descricao}\n"
            f"Posso fazer? Responda **s** ou **n** (ou Ctrl+PgUp / Ctrl+PgDn). "
            f"Sem resposta em {OBJETIVO_ESPERA_AUTORIZACAO}s eu **não** faço.",
        )
        try:
            from voz import tocar_bip
            tocar_bip(500, 0.15)
        except Exception:
            pass
        limite = time.time() + OBJETIVO_ESPERA_AUTORIZACAO
        while time.time() < limite and not evento.is_set() and not parar.is_set():
            evento.wait(0.3)
    finally:
        estado.remover_autorizacao(token)
    return resposta["ok"]


def _vigiar_ctrl_end(parar, fim):
    """Ctrl+End cancela o objetivo. Só fica ativo enquanto há um objetivo rodando (não rouba o atalho dos outros programas)."""
    import ctypes
    user32 = ctypes.windll.user32
    while not fim.is_set():
        if (user32.GetAsyncKeyState(0x11) & 0x8000) and (user32.GetAsyncKeyState(0x23) & 0x8000):
            parar.set()
            return
        fim.wait(0.05)


# nome do programa (chave do programas.json) -> executáveis que o processo da janela costuma ter
_EXES_PROGRAMA = {
    "navegador": {"opera.exe"}, "opera": {"opera.exe"}, "opera gx": {"opera.exe"},
    "discord": {"discord.exe"}, "spotify": {"spotify.exe"}, "steam": {"steam.exe"},
    "vscode": {"code.exe"}, "vs code": {"code.exe"}, "obs": {"obs64.exe", "obs32.exe"},
    "terminal": {"windowsterminal.exe"}, "calculadora": {"calculatorapp.exe", "calc.exe", "calculator.exe"},
    "bloco de notas": {"notepad.exe"}, "gerenciador de tarefas": {"taskmgr.exe"}, "explorador": {"explorer.exe"},
    "roblox": {"robloxplayerbeta.exe"}, "minecraft": {"minecraft.exe", "javaw.exe"},
    "whatsapp": {"whatsapp.exe", "whatsapp.root.exe"}, "obsidian": {"obsidian.exe"},
    "epic games": {"epicgameslauncher.exe"}, "curseforge": {"curseforge.exe"},
    "xampp": {"xampp-control.exe"}, "intellij": {"idea64.exe"}, "parsec": {"parsecd.exe"},
}


def _janela_do_programa(janelas, nome, caminho=""):
    """Janela já aberta do programa `nome` (ou None). Compara o executável do processo e, para nomes
    longos, o nome dentro do título/exe. Nomes curtos (ex.: "obs") só valem pelo executável."""
    from acoes.sistema import _sem_acento
    nome = (nome or "").strip().lower()
    exes = set(_EXES_PROGRAMA.get(nome, ()))
    base = os.path.basename(str(caminho).strip('"').split('" ')[0].split(" --")[0]).lower()
    if base.endswith(".exe") and base not in ("update.exe", "cmd.exe", "powershell.exe"):
        exes.add(base)
    for j in janelas:
        if j.get("exe") and j["exe"] in exes:
            return j
    if len(nome) >= 5:
        palavras = _sem_acento(nome).split()
        for j in janelas:
            if all(p in _sem_acento(f"{j['titulo']} {j.get('exe', '')}") for p in palavras):
                return j
    return None


def _programa_ja_aberto(sis, texto):
    """Resolve `texto` para um programa de programas.json (mesma busca do abrir_programa) e devolve
    (nome, janela) se ele já tem janela aberta; senão (nome ou None, None)."""
    from config import carregar_programas
    progs = carregar_programas()
    busca = (texto or "").strip().lower().rstrip("?.!")
    chave = busca if busca in progs else None
    if not chave:
        sem_esp = busca.replace(" ", "")
        for k in progs:
            if k in busca or busca in k or k.replace(" ", "") == sem_esp:
                chave = k
                break
    if not chave:
        return None, None
    return chave, _janela_do_programa(sis.listar_janelas(), chave, progs[chave])


def _esperar_janela_nova(sis, antes, parar, limite):
    """Depois de abrir um programa: espera aparecer uma janela que não existia (ou estoura o limite)."""
    fim = time.time() + limite
    while time.time() < fim and not parar.is_set():
        novas = [j for j in sis.listar_janelas() if j["hwnd"] not in antes]
        if novas:
            parar.wait(0.8)                                  # deixa a janela terminar de desenhar
            return [j for j in sis.listar_janelas() if j["hwnd"] not in antes] or novas
        parar.wait(0.5)
    return []


def _loop_objetivo(objetivo):
    from PIL import Image
    from acoes.captura import acao_capturar_tela_geo, geometria_telas, _para_jpeg, _extrair_json
    from acoes.cerebro import descrever_imagem_gemini
    from acoes import sistema as sis
    from config import carregar_programas

    parar = _objetivo["parar"]
    inicio = time.time()
    historico, assinaturas = [], []
    passo = falhas_ia = sem_mudanca = 0
    ultima_pos = None
    ultima_acao = None          # (miniatura antes da ação, se a ação mexe na tela) para conferir se a tela reagiu
    png = None
    tela_obj = OBJETIVO_MONITOR  # tela que o agente está vendo; acompanha a janela que ele foca/move
    programas = ", ".join(sorted(carregar_programas().keys())[:60]) or "(nenhum cadastrado)"
    abertos = set()             # programas/links que este objetivo já abriu (não reabre)

    def _fim(ok, resumo):
        _avisar(f"{'✅' if ok else '⚠️'} **Objetivo {'concluído' if ok else 'não concluído'}:** {resumo}",
                bips=3 if ok else 1)
        if png:
            _enviar_imagem_dono(_para_jpeg(Image.open(io.BytesIO(png)), largura_max=1280), "objetivo.jpg", "📸 Última tela:")

    while True:
        if parar.is_set():
            _avisar("🛑 Objetivo cancelado.", bips=1)
            return
        if passo >= OBJETIVO_MAX_PASSOS:
            _fim(False, f"cheguei ao limite de {OBJETIVO_MAX_PASSOS} passos.")
            return
        if time.time() - inicio > OBJETIVO_LIMITE_MIN * 60:
            _fim(False, f"passou de {OBJETIVO_LIMITE_MIN} min.")
            return
        if ultima_pos is not None:
            mx, my = sis.posicao_mouse()
            if abs(mx - ultima_pos[0]) > OBJETIVO_TOLERANCIA_MOUSE or abs(my - ultima_pos[1]) > OBJETIVO_TOLERANCIA_MOUSE:
                _avisar("✋ Você mexeu no mouse, então parei o objetivo para não atrapalhar.", bips=1)
                return

        try:
            png, geo = acao_capturar_tela_geo(tela_obj)
        except Exception as e:
            _fim(False, f"não consegui capturar a tela {tela_obj} ({e}).")
            return
        img = Image.open(io.BytesIO(png)).convert("RGB")
        W, H = img.size
        mini = _miniatura(png)
        try:
            n_telas = len(geometria_telas())
            janelas_txt = sis.descrever_janelas(limite=30)
        except Exception as e:
            n_telas, janelas_txt = "?", f"(não consegui listar as janelas: {e})"

        # a tela reagiu à ação anterior?
        if ultima_acao is not None:
            mini_antes, mexeu = ultima_acao
            mudou = _mudou_local(mini_antes, mini, OBJETIVO_LIMIAR_TELA)
            if historico:
                historico[-1] += " → a tela mudou" if mudou else " → a tela NÃO mudou"
            if mexeu:
                sem_mudanca = 0 if mudou else sem_mudanca + 1
                if sem_mudanca >= 4:
                    _fim(False, "as últimas ações não mudaram nada na tela; parei.")
                    return
            ultima_acao = None

        try:
            todas = sis.listar_janelas()
            ja_abertos = sorted(k for k, cam in carregar_programas().items() if _janela_do_programa(todas, k, cam))
        except Exception:
            ja_abertos = []
        passo += 1
        prompt = (
            f"OBJETIVO: {objetivo}\n"
            f"Passo {passo} (máximo {OBJETIVO_MAX_PASSOS}).\n"
            f"Você está vendo a TELA {tela_obj} (de {n_telas}).\n"
            f"Janelas abertas agora (da mais à frente para a mais ao fundo):\n{janelas_txt}\n"
            f"Programas que abrir_programa conhece: {programas}\n"
            f"Desses, JÁ TÊM JANELA ABERTA agora (use focar_janela, não abrir_programa): {', '.join(ja_abertos) or 'nenhum'}\n"
            "Ações já feitas (a última é a mais recente):\n"
            + ("\n".join(historico[-10:]) or "(nenhuma ainda)")
            + "\n\nOlhe a captura atual e responda com a próxima ação."
        )
        texto, origem = descrever_imagem_gemini(
            _para_jpeg(img, largura_max=1600), prompt, max_tokens=2500,
            prompt_sistema=PROMPT_SISTEMA_OBJETIVO, modelos=MODELOS_OBJETIVO,
            timeout=40, thinking="low", json_resposta=True,
        )
        if parar.is_set():
            continue                                   # o topo do laço avisa o cancelamento
        d = _extrair_json(texto) if texto else None
        acao = str((d or {}).get("acao", "")).strip().lower()
        if acao not in _ACOES_OBJETIVO:
            falhas_ia += 1
            print(f"[Objetivo] resposta inválida do Gemini ({falhas_ia}/3): {str(texto)[:150]}")
            if falhas_ia >= 3:
                _fim(False, "o Gemini não respondeu direito 3 vezes seguidas.")
                return
            parar.wait(2)
            continue
        falhas_ia = 0

        alvo = str(d.get("alvo") or "").strip()
        txt = str(d.get("texto") or "").strip()
        box = d.get("box_2d")
        detalhe = alvo or txt
        print(f"[Objetivo] passo {passo} via {origem}: {acao} {detalhe} | {d.get('pensamento', '')}")

        if acao == "concluir":
            _fim(True, str(d.get("resumo") or "feito."))
            return
        if acao == "falhar":
            _fim(False, str(d.get("resumo") or "não consegui."))
            return

        assinaturas.append((acao, detalhe.lower()))
        if len(assinaturas) >= 3 and assinaturas[-1] == assinaturas[-2] == assinaturas[-3] and acao != "esperar":
            _fim(False, f"fiquei repetindo «{acao} {detalhe}» sem progresso.")
            return

        descricao = f"{acao.replace('_', ' ')} {detalhe}".strip()
        _avisar(f"🎯 **Passo {passo}:** {descricao}", bips=0)

        if OBJETIVO_PEDIR_AUTORIZACAO and (d.get("sensivel") is True or _SENSIVEL.search(f"{alvo} {txt}")):
            if not _autorizar_acao(descricao, png, box):
                historico.append(f"{passo}. {descricao} → NEGADO pelo dono (não faça isso; escolha outro caminho ou falhe)")
                continue

        resultado = "ok"
        try:
            if acao in ("clicar", "duplo_clique", "clique_direito", "rolar"):
                if box:
                    y0, x0, y1, x1 = [max(0.0, min(1000.0, float(v))) for v in box]
                    cx = geo["left"] + int((x0 + x1) / 2000 * W)
                    cy = geo["top"] + int((y0 + y1) / 2000 * H)
                elif acao == "rolar":
                    cx, cy = geo["left"] + W // 2, geo["top"] + H // 2
                else:
                    raise ValueError("faltou o box_2d")
                if acao == "rolar":
                    sis.mouse_rolar(cx, cy, 3 if str(d.get("direcao", "")).lower().startswith("cim") else -3)
                else:
                    sis.mouse_clicar(cx, cy, "direito" if acao == "clique_direito" else "esquerdo",
                                     duplo=(acao == "duplo_clique"))
                ultima_pos = (cx, cy)
            elif acao == "digitar":
                if not txt:
                    raise ValueError("faltou o texto")
                sis.teclado_digitar(txt[:300])
                resultado = f"ok (janela em foco: «{sis.titulo_janela_foco()[:50]}»)"
            elif acao == "tecla":
                if not sis.teclado_combinacao(txt):
                    raise ValueError(f"tecla não reconhecida: {txt}")
                resultado = f"ok (janela em foco: «{sis.titulo_janela_foco()[:50]}»)"
            elif acao in _ACOES_JANELA:
                if not txt:
                    raise ValueError("faltou o trecho do título da janela em \"texto\"")
                ok_j, msg_j, tela_final = sis.acao_janela(txt, _ACOES_JANELA[acao], d.get("tela"))
                resultado = msg_j if ok_j else f"FALHOU: {msg_j}"
                if tela_final and acao != "minimizar_janela":
                    tela_obj = tela_final                  # passa a ver a tela onde a janela ficou
                ultima_pos = None                          # o mouse não se mexeu; evita falso "você mexeu"
            elif acao == "abrir_programa":
                chave = (acao, txt.strip().lower())
                nome_prog, janela_prog = _programa_ja_aberto(sis, txt)
                if janela_prog:
                    # trava no código: se já existe janela do programa, NUNCA abre outra; só traz a existente para a frente
                    ok_f = sis.focar_janela(janela_prog["hwnd"])
                    agora = next((x for x in sis.listar_janelas() if x["hwnd"] == janela_prog["hwnd"]), None)
                    if agora and agora["tela"]:
                        tela_obj = agora["tela"]
                    ultima_pos = None
                    resultado = (f"NÃO ABRI DE NOVO: «{janela_prog['titulo'][:50]}» já estava aberto "
                                 f"(tela {agora['tela'] if agora else '?'}); "
                                 + ("coloquei em foco. Use essa janela." if ok_f else "tentei focar mas não ficou em foco; use focar_janela."))
                elif chave in abertos:
                    resultado = "JÁ FOI ABERTO neste objetivo (não abra de novo): veja a lista de janelas e use focar_janela"
                    parar.wait(1)
                else:
                    abertos.add(chave)
                    antes = {j["hwnd"] for j in sis.listar_janelas()}
                    msg = str(sis.acao_abrir_programa(txt)).strip()[:80]
                    novas = _esperar_janela_nova(sis, antes, parar, OBJETIVO_ESPERA_JANELA_NOVA)
                    if novas:
                        resultado = f"{msg} → abriu: " + "; ".join(f"«{j['titulo'][:50]}» (tela {j['tela']})" for j in novas[:3])
                        if novas[0]["tela"]:
                            tela_obj = novas[0]["tela"]
                    else:
                        resultado = (f"{msg} → nenhuma janela nova apareceu em {OBJETIVO_ESPERA_JANELA_NOVA}s "
                                     f"(talvez já estivesse aberto: confira a lista de janelas)")
            elif acao == "abrir_link":
                chave = (acao, txt.strip().lower())
                if chave in abertos:
                    resultado = "JÁ FOI ABERTO neste objetivo (não abra de novo)"
                else:
                    abertos.add(chave)
                    resultado = str(sis.acao_abrir_link(txt)).strip()[:120]
                parar.wait(OBJETIVO_ESPERA_ABRIR)
            elif acao == "esperar":
                parar.wait(max(1, min(20, int(float(d.get("segundos") or 3)))))
        except Exception as e:
            resultado = f"FALHOU: {e}"

        historico.append(f"{passo}. {descricao} → {resultado}")
        if acao != "esperar" and not resultado.startswith("FALHOU"):
            parar.wait(OBJETIVO_PAUSA)
        ultima_acao = (mini, acao in _ACOES_QUE_MEXEM)


def _thread_objetivo(objetivo):
    fim = threading.Event()
    threading.Thread(target=_vigiar_ctrl_end, args=(_objetivo["parar"], fim), daemon=True).start()
    try:
        _loop_objetivo(objetivo)
    except Exception as e:
        print(f"[ERRO Objetivo]: {e}")
        _avisar(f"⚠️ O objetivo parou por um erro: `{e}`", bips=1)
    finally:
        fim.set()
        with _obj_lock:
            _objetivo["ativo"] = False


def acao_iniciar_objetivo(objetivo):
    from acoes.captura import acao_capturar_tela_geo
    objetivo = (objetivo or "").strip()
    if len(objetivo) < 3:
        return "⚠️ Me diz qual é o objetivo (ex.: `objetivo abre o roblox e entra no jogo da fulana`)."
    try:
        acao_capturar_tela_geo(OBJETIVO_MONITOR)        # só para validar que dá para ver a tela
    except Exception as e:
        return f"⚠️ Não consegui acessar a tela {OBJETIVO_MONITOR}: `{e}`"

    with _obj_lock:
        if _objetivo["ativo"]:
            return (f"⚠️ Já estou cumprindo um objetivo: **{_objetivo['texto']}**.\n"
                    f"Diga \"para o objetivo\" (ou aperte Ctrl+End) para cancelar.")
        _objetivo.update(ativo=True, texto=objetivo)
        _objetivo["parar"].clear()

    threading.Thread(target=_thread_objetivo, args=(objetivo,), daemon=True).start()
    return (f"🎯 **Objetivo aceito:** {objetivo}\n"
            f"Vou olhando a tela e agindo. Não mexa no mouse. Para cancelar: Ctrl+End ou \"para o objetivo\".")


def acao_parar_objetivo():
    with _obj_lock:
        if not _objetivo["ativo"]:
            return "Não há nenhum objetivo em andamento."
        _objetivo["parar"].set()
        texto = _objetivo["texto"]
    return f"🛑 Cancelando o objetivo: **{texto}**..."
