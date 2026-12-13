"""Objetivos agendados: "agende objetivo todo dia às 22h: <o que fazer>".

Guarda os agendamentos em config/objetivos_agendados.json e, de 20 em 20 segundos, uma thread vê o que venceu. Antes de
começar, o Oswaldo avisa no Discord e espera AGENDADO_AVISO_S segundos (dá tempo de cancelar). Depois é um objetivo
normal: ações sensíveis continuam pedindo autorização, e sem resposta em 45s a ação NÃO é feita.
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

from config import PASTA_CONFIG

ARQUIVO_AGENDADOS = os.path.join(PASTA_CONFIG, "objetivos_agendados.json")
AGENDADOR_ATIVO = True               # False desliga o agendador (os agendamentos continuam guardados)
AGENDADOR_INTERVALO_S = 20           # de quanto em quanto tempo ele olha o que venceu
AGENDADO_AVISO_S = 60                # contagem regressiva avisada no Discord antes de começar (dá tempo de cancelar)
AGENDADO_TOLERANCIA_MIN = 10         # se o horário passou há até isso (PC ocupado, Oswaldo iniciou tarde), ainda roda
AGENDADOS_MAX = 20

_lock = threading.RLock()
_pendente = {"id": None, "cancelar": None}      # contagem regressiva em andamento
_lock_pendente = threading.Lock()

_DE_ACENTOS = str.maketrans("áàâãäéèêëíìîïóòôõöúùûüç", "aaaaaeeeeiiiiooooouuuuc")   # 1 para 1: os índices não mudam
_DIAS = {"segunda": 0, "terca": 1, "quarta": 2, "quinta": 3, "sexta": 4, "sabado": 5, "domingo": 6}
_NOMES = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]

_RE_HORA = re.compile(r"(?<!\d)(\d{1,2})\s*(?:h(?:oras?)?(?![a-z])|:)\s*(\d{2})?(?!\d)")    # 22h, 22h30, 22:30, 22 horas
_RE_HORA_AS = re.compile(r"\bas\s+(\d{1,2})\b(?!\s*(?:dias?|min|:))")
_RE_MEIA = re.compile(r"\bmeia[\s-]?noite\b|\bmeio[\s-]?dia\b")
_RE_DAQUI = re.compile(r"\bdaqui\s+(?:a\s+)?(\d+)\s*(min\w*|hora\w*|h)\b")
_RE_DIAS_SEGUE = re.compile(
    r"^\s*(?:de\s+)?(?:todo\s+dia|todos\s+os\s+dias|diariamente|dias?\s+uteis|segunda\s+(?:a|ate)\s+sexta|fins?\s+de\s+semana|"
    r"(?:toda|todas|todo|todos)\s+(?:as\s+|os\s+)?(?:segunda|terca|quarta|quinta|sexta|sabado|domingo)s?(?:-feira)?|amanha|hoje)\b")

AJUDA = ("Use assim: `agende objetivo todo dia às 22h: <o que fazer>`.\n"
         "Quando pode ser: `todo dia às 22h`, `de segunda a sexta às 8:30`, `toda quarta às 20h`, `amanhã às 15h`, "
         "`hoje às 23h`, `daqui a 10 minutos` ou só `às 22h` (uma vez).")


def _plain(s):
    return str(s or "").lower().translate(_DE_ACENTOS)


# ---------------------------------------------------------------- armazenamento
def _carregar():
    try:
        with open(ARQUIVO_AGENDADOS, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return [e for e in dados if isinstance(e, dict) and isinstance(e.get("id"), int)] if isinstance(dados, list) else []
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"[AVISO Agendados] não consegui ler {ARQUIVO_AGENDADOS}: {e}")
        return []


def _salvar(lista):
    os.makedirs(os.path.dirname(ARQUIVO_AGENDADOS), exist_ok=True)
    tmp = ARQUIVO_AGENDADOS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lista, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ARQUIVO_AGENDADOS)


# ---------------------------------------------------------------- interpretar "quando"
def _fim_do_quando(plain):
    """Índice em que termina a expressão de horário (e os dias que vêm colados nela) dentro de `plain`; None se não achou."""
    m = _RE_DAQUI.search(plain) or _RE_MEIA.search(plain) or _RE_HORA.search(plain) or _RE_HORA_AS.search(plain)
    if not m:
        return None
    fim = m.end()
    m2 = _RE_DIAS_SEGUE.match(plain[fim:])
    return fim + m2.end() if m2 else fim


def interpretar_quando(quando, agora=None):
    """'todo dia às 22h' -> {'hora': '22:00', 'dias': [0..6] ou None, 'data': 'YYYY-MM-DD' ou None}. ValueError com a explicação se não der."""
    agora = agora or datetime.now()
    q = _plain(quando)

    m = _RE_DAQUI.search(q)
    if m:
        n = int(m.group(1))
        alvo = agora + (timedelta(minutes=n) if m.group(2).startswith("min") else timedelta(hours=n))
        return {"hora": alvo.strftime("%H:%M"), "dias": None, "data": alvo.strftime("%Y-%m-%d")}

    if "meia noite" in q or "meia-noite" in q or "meianoite" in q:
        h, mi = 0, 0
    elif _RE_MEIA.search(q):
        h, mi = 12, 0
    else:
        m = _RE_HORA.search(q)
        if m:
            h, mi = int(m.group(1)), int(m.group(2) or 0)
        else:
            m = _RE_HORA_AS.search(q)
            if not m:
                raise ValueError("não achei o horário (ex.: `às 22h`, `8:30`, `daqui a 10 minutos`)")
            h, mi = int(m.group(1)), 0
        if "tarde" in q or "noite" in q:
            h = h + 12 if 1 <= h <= 11 else h
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"horário inválido ({h}:{mi:02d})")
    hora = f"{h:02d}:{mi:02d}"

    dias = None
    if re.search(r"\b(?:todo\s+dia|todos\s+os\s+dias|diariamente)\b", q):
        dias = list(range(7))
    elif re.search(r"\bsegunda\s+(?:a|ate)\s+sexta\b|\bdias?\s+uteis\b|\bdias\s+de\s+semana\b", q):
        dias = [0, 1, 2, 3, 4]
    elif re.search(r"\bfins?\s+de\s+semana\b|\bsabado\s+e\s+domingo\b", q):
        dias = [5, 6]
    else:
        achados = sorted({n for nome, n in _DIAS.items() if re.search(rf"\b{nome}s?(?:-feira)?\b", q)})
        recorrente = (re.search(r"\b(?:toda|todas|todo|todos|cada)\b", q)
                      or re.search(r"\b(?:segunda|terca|quarta|quinta|sexta|sabado|domingo)s\b", q) or len(achados) >= 2)
        if achados and recorrente:
            dias = achados
        elif achados:                                   # "segunda às 9h": uma vez, na próxima segunda
            alvo_dia = achados[0]
            dt = datetime.strptime(f"{agora:%Y-%m-%d} {hora}", "%Y-%m-%d %H:%M")
            falta = (alvo_dia - agora.weekday()) % 7
            if falta == 0 and dt <= agora:
                falta = 7
            return {"hora": hora, "dias": None, "data": (agora + timedelta(days=falta)).strftime("%Y-%m-%d")}
    if dias is not None:
        return {"hora": hora, "dias": dias, "data": None}

    dt_hoje = datetime.strptime(f"{agora:%Y-%m-%d} {hora}", "%Y-%m-%d %H:%M")
    if re.search(r"\bamanha\b", q):
        data = (agora + timedelta(days=1)).strftime("%Y-%m-%d")
    elif re.search(r"\bhoje\b", q):
        if dt_hoje <= agora:
            raise ValueError(f"esse horário ({hora}) já passou hoje")
        data = agora.strftime("%Y-%m-%d")
    else:
        data = agora.strftime("%Y-%m-%d") if dt_hoje > agora else (agora + timedelta(days=1)).strftime("%Y-%m-%d")
    return {"hora": hora, "dias": None, "data": data}


def _descrever(e, agora=None):
    agora = agora or datetime.now()
    if e.get("dias") is None:
        d = datetime.strptime(e["data"], "%Y-%m-%d").date()
        rel = "hoje" if d == agora.date() else "amanhã" if d == (agora + timedelta(days=1)).date() else d.strftime("%d/%m")
        return f"{rel} às {e['hora']}"
    dias = sorted(e["dias"])
    if dias == list(range(7)):
        return f"todo dia às {e['hora']}"
    if dias == [0, 1, 2, 3, 4]:
        return f"de segunda a sexta às {e['hora']}"
    if dias == [5, 6]:
        return f"nos fins de semana às {e['hora']}"
    return f"{', '.join(_NOMES[d] for d in dias)} às {e['hora']}"


def _proxima(e, agora):
    """Próximo disparo (datetime) de um agendamento, contando a janela de tolerância; None se não há mais."""
    hh, mm = map(int, e["hora"].split(":"))
    tol = timedelta(minutes=AGENDADO_TOLERANCIA_MIN)
    if e.get("dias") is None:
        return datetime.strptime(f"{e['data']} {e['hora']}", "%Y-%m-%d %H:%M")
    for i in range(8):
        dia = (agora + timedelta(days=i)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if dia.weekday() in e["dias"] and dia + tol > agora and not (e.get("ultimo") == dia.strftime("%Y-%m-%d")):
            return dia
    return None


# ---------------------------------------------------------------- comandos do dono
def agendar_de_texto(resto, agora=None):
    """`resto` é o que vem depois de 'agende objetivo'. Devolve a resposta para o dono."""
    agora = agora or datetime.now()
    resto = (resto or "").strip()
    plain = _plain(resto)
    fim = _fim_do_quando(plain)
    if fim is None:
        return f"⚠️ Não entendi quando começar.\n{AJUDA}"
    quando, objetivo = resto[:fim], re.sub(r"^[\s:,;.\-–—]+", "", resto[fim:]).strip()
    objetivo = re.sub(r"^(?:o\s+)?objetivo\s*(?:de|:)?\s*", "", objetivo, flags=re.IGNORECASE).strip()
    if len(objetivo) < 3:
        return f"⚠️ Faltou dizer o que fazer.\n{AJUDA}"
    try:
        quando_d = interpretar_quando(quando, agora)
    except ValueError as e:
        return f"⚠️ {e}.\n{AJUDA}"
    with _lock:
        lista = _carregar()
        if len(lista) >= AGENDADOS_MAX:
            return f"⚠️ Já tenho {AGENDADOS_MAX} objetivos agendados. Apague algum com `cancela agendado <número>`."
        novo_id = max([e["id"] for e in lista] + [0]) + 1
        e = {"id": novo_id, "objetivo": objetivo, **quando_d, "ultimo": None, "criado": agora.strftime("%Y-%m-%d %H:%M")}
        lista.append(e)
        _salvar(lista)
    prox = _proxima(e, agora)
    return (f"⏰ **Objetivo agendado #{novo_id}:** {_descrever(e, agora)}\n> {objetivo}\n"
            + (f"Próxima execução: {prox:%d/%m %H:%M}.\n" if prox else "")
            + f"Antes de começar eu aviso aqui e espero {AGENDADO_AVISO_S}s. Para cancelar: `cancela agendado {novo_id}`.")


def listar_texto(agora=None):
    agora = agora or datetime.now()
    with _lock:
        lista = _carregar()
    if not lista:
        return "⏰ Não há objetivos agendados. " + AJUDA
    linhas = [f"⏰ **Objetivos agendados** ({len(lista)}):"]
    for e in sorted(lista, key=lambda e: e["id"]):
        prox = _proxima(e, agora)
        linhas.append(f"**#{e['id']}** {_descrever(e, agora)}" + (f" (próxima: {prox:%d/%m %H:%M})" if prox else "")
                      + f"\n  > {e['objetivo'][:120]}")
    linhas.append("Para apagar: `cancela agendado <número>`.")
    return "\n".join(linhas)


def remover(aid):
    with _lock:
        lista = _carregar()
        restantes = [e for e in lista if e["id"] != aid]
        if len(restantes) == len(lista):
            return f"⚠️ Não achei o agendado #{aid}. Veja os números com `objetivos agendados`."
        _salvar(restantes)
    with _lock_pendente:
        if _pendente["id"] == aid and _pendente["cancelar"] is not None:
            _pendente["cancelar"].set()
    return f"🗑️ Agendado #{aid} cancelado."


def contagem_pendente():
    with _lock_pendente:
        return _pendente["cancelar"] is not None and not _pendente["cancelar"].is_set()


def cancelar_contagem():
    """Cancela a contagem regressiva de um objetivo agendado que ainda não começou. Devolve a mensagem, ou None se não havia."""
    with _lock_pendente:
        ev, aid = _pendente["cancelar"], _pendente["id"]
        if ev is None or ev.is_set():
            return None
        ev.set()
    return f"🛑 Objetivo agendado #{aid} cancelado antes de começar (ele pula só esta vez)."


# ---------------------------------------------------------------- agendador
def _marcar(aid, hoje, remover_se_unico):
    with _lock:
        lista = _carregar()
        for e in list(lista):
            if e["id"] == aid:
                if remover_se_unico and e.get("dias") is None:
                    lista.remove(e)
                else:
                    e["ultimo"] = hoje
        _salvar(lista)


def verificar_agora(agora, executar, avisar, ocupado):
    """Uma passada do agendador: dispara o que venceu. `executar(texto)` inicia o objetivo e devolve a resposta,
    `avisar(texto)` fala com o dono e `ocupado()` diz se já há um objetivo rodando. Devolve os ids disparados."""
    disparados = []
    hoje = agora.strftime("%Y-%m-%d")
    tol = timedelta(minutes=AGENDADO_TOLERANCIA_MIN)
    with _lock:
        lista = _carregar()
    for e in lista:
        hh, mm = map(int, e["hora"].split(":"))
        if e.get("dias") is None:
            venc = datetime.strptime(f"{e['data']} {e['hora']}", "%Y-%m-%d %H:%M")
        elif agora.weekday() in e["dias"]:
            venc = agora.replace(hour=hh, minute=mm, second=0, microsecond=0)
        else:
            continue
        if e.get("ultimo") == hoje or agora < venc:
            continue
        if agora > venc + tol:                                        # perdeu a janela (PC desligado, por exemplo)
            if e.get("dias") is None:
                avisar(f"⏭️ Pulei o objetivo agendado #{e['id']} ({e['hora']}): o horário passou e eu não estava disponível.\n> {e['objetivo']}")
                _marcar(e["id"], hoje, True)
            continue
        if ocupado():
            continue                                                  # tenta de novo na próxima passada, até a tolerância acabar
        ev = threading.Event()
        with _lock_pendente:
            _pendente.update(id=e["id"], cancelar=ev)
        avisar(f"⏰ O objetivo agendado #{e['id']} começa em {AGENDADO_AVISO_S}s:\n> {e['objetivo']}\n"
               f"Para impedir: `cancela agendado {e['id']}` ou `para o objetivo`.")
        cancelado = ev.wait(AGENDADO_AVISO_S)
        with _lock_pendente:
            _pendente.update(id=None, cancelar=None)
        if cancelado:
            _marcar(e["id"], hoje, True)                              # pula só esta vez (o recorrente volta amanhã)
            continue
        if ocupado():
            continue                                                  # começou outro objetivo durante a contagem
        resposta = executar(e["objetivo"])
        if str(resposta).startswith("🎯"):
            _marcar(e["id"], hoje, True)
            disparados.append(e["id"])
        else:
            avisar(f"⚠️ Não consegui iniciar o objetivo agendado #{e['id']}:\n{resposta}")
            if not ocupado():
                _marcar(e["id"], hoje, False)                         # falha de verdade: não fica tentando sem parar
    return disparados


def loop_agendador_objetivos():
    """Thread do agendador (iniciada no main.pyw)."""
    from acoes.monitor import _avisar, acao_iniciar_objetivo, objetivo_em_andamento
    time.sleep(15)                                                    # dá tempo do bot do Discord conectar
    while True:
        if AGENDADOR_ATIVO:
            try:
                verificar_agora(datetime.now(), acao_iniciar_objetivo, lambda t: _avisar(t, bips=1), objetivo_em_andamento)
            except Exception as e:
                print(f"[ERRO Agendador] {e}")
        time.sleep(AGENDADOR_INTERVALO_S)
