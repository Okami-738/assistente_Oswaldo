"""Receitas aprendidas pelo agente de objetivos.

Quando um objetivo termina bem, uma chamada curta ao Gemini transforma o que aconteceu em dicas REAPROVEITÁVEIS
("como abrir tal pasta", "tal programa demora para abrir"). Num objetivo parecido, as receitas mais próximas entram
no prompt do agente. Tudo fica em config/receitas_objetivo.json (dá para editar à mão) e o dono pode ver e apagar
pelo chat: "receitas do objetivo" e "esquece receita 3".
"""
import json
import math
import os
import re
import threading
from datetime import datetime

from config import PASTA_CONFIG

ARQUIVO_RECEITAS = os.path.join(PASTA_CONFIG, "receitas_objetivo.json")
RECEITAS_MAX = 60                 # receitas guardadas; passou disso saem as menos úteis/mais antigas
RECEITAS_DICAS_MAX = 8            # dicas por receita
RECEITAS_NO_PROMPT = 3            # quantas receitas (as mais parecidas com o objetivo) entram no prompt
RECEITAS_CHARS_PROMPT = 1500      # tamanho máximo do bloco de receitas no prompt
RECEITAS_SCORE_MIN = 0.18         # parecença mínima (0 a ~1) para uma receita entrar no prompt
RECEITAS_COMUNS_MIN = 2           # palavras em comum mínimas (ou uma "palavra-chave" da receita citada no objetivo)
RECEITAS_MESCLAR_MIN = 0.6        # parecença a partir da qual uma receita nova é fundida na antiga em vez de criar outra
DICA_MAX_CHARS = 200

_lock = threading.RLock()

_DE_ACENTOS = str.maketrans("áàâãäéèêëíìîïóòôõöúùûüç", "aaaaaeeeeiiiiooooouuuuc")
_STOP = {
    "de", "da", "do", "das", "dos", "para", "pra", "pro", "com", "sem", "uma", "uns", "umas", "que", "por", "num", "numa",
    "nos", "nas", "aos", "the", "seu", "sua", "meu", "minha", "ele", "ela", "isso", "esse", "essa", "este", "esta", "caso",
    "quando", "depois", "antes", "entao", "tambem", "muito", "mais", "menos", "faca", "fazer", "faz", "abre", "abra",
    "abrir", "vai", "ter", "tem", "ser", "estao", "qual", "quais", "onde", "como", "sobre", "ate", "mas", "nao", "sim",
    "pelo", "pela", "veja", "ver", "tente", "outro", "outra", "algum", "alguma", "ainda", "pode", "poder", "deve",
}
# dicas que parecem conter dado pessoal/segredo não são guardadas
_SENSIVEL = re.compile(
    r"senha|password|passwd|token|api[\s_-]?key|cart[aã]o|cvv|\bpix\b|\bcpf\b|[\w.+-]+@[\w-]+\.[\w.]+|\b\d{9,}\b",
    re.IGNORECASE,
)

PROMPT_SISTEMA_RECEITA = (
    "Você extrai RECEITAS reaproveitáveis do que um agente que controla um PC Windows fez para cumprir, com sucesso, um objetivo "
    "do dono. Você recebe o objetivo, o resultado final, as ações do agente (com o resultado de cada uma) e, se houver, as DICAS "
    "DO DONO.\n"
    "Responda SOMENTE com um JSON: {\"palavras\": [...], \"dicas\": [...]}.\n"
    "- palavras: até 10 itens (1 a 3 palavras, minúsculas) com os programas, sites, pastas, jogos ou assuntos envolvidos. "
    "Servem para achar esta receita em objetivos futuros parecidos.\n"
    "- dicas: até 6 frases curtas (no máximo 200 caracteres cada), úteis em OUTROS objetivos parecidos. Escreva COMO fazer: qual "
    "programa abrir e com que nome, onde ficam pastas, botões e menus, atalhos de teclado que funcionaram, tempos de espera, "
    "armadilhas (o que NÃO funcionou e o que funcionou no lugar).\n"
    "- As DICAS DO DONO têm prioridade máxima: o dono sabe como o PC dele funciona. Inclua-as, de forma reaproveitável.\n"
    "- NÃO inclua: senhas, dados pessoais, o texto exato de mensagens enviadas, nomes de pessoas, nem fatos específicos desta "
    "execução (listas lidas na tela, resultados de pesquisa, preços, o item que foi escolhido).\n"
    "- Se não houver nada reaproveitável, responda {\"palavras\": [], \"dicas\": []}."
)


# ---------------------------------------------------------------- texto
def _plain(texto):
    return str(texto or "").lower().translate(_DE_ACENTOS)


_RE_FINAL = re.compile(r"(?:ando|endo|indo|ado|ido|ar|er|ir|ou|e|a|o|s)$")


def _radical(t):
    """Radical grosseiro (baixar/baixe -> baix; jogos -> jogo; downloads -> download) para casar frases reescritas."""
    if len(t) >= 5:
        r = _RE_FINAL.sub("", t, count=1)
        if len(r) >= 4:
            return r
    return t


def _tokens(texto):
    return {_radical(t) for t in re.findall(r"[a-z0-9]+", _plain(texto)) if len(t) >= 3 and t not in _STOP}


def _cos(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / math.sqrt(len(a) * len(b))


def _parecenca_fusao(a, b):
    """Quão 'a mesma tarefa' são dois conjuntos de palavras: cosseno, ou (com 3+ palavras em comum) a fração do menor que está no outro."""
    comuns = len(a & b)
    if not comuns:
        return 0.0
    cobertura = comuns / min(len(a), len(b)) if comuns >= 3 else 0.0   # 0.5 já é 'mesma tarefa, frase diferente'
    return max(_cos(a, b), RECEITAS_MESCLAR_MIN if cobertura >= 0.5 else 0.0)


def _tokens_receita(r):
    return _tokens(r.get("objetivo", "")) | _tokens(" ".join(r.get("palavras", [])))


# ---------------------------------------------------------------- arquivo
def _carregar():
    try:
        with open(ARQUIVO_RECEITAS, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return [r for r in dados if isinstance(r, dict) and isinstance(r.get("id"), int)] if isinstance(dados, list) else []
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"[AVISO Receitas] não consegui ler {ARQUIVO_RECEITAS}: {e}")
        return []


def _salvar(lista):
    os.makedirs(os.path.dirname(ARQUIVO_RECEITAS), exist_ok=True)
    tmp = ARQUIVO_RECEITAS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lista, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ARQUIVO_RECEITAS)


# ---------------------------------------------------------------- uso no objetivo
def buscar(objetivo, n=RECEITAS_NO_PROMPT):
    """Receitas mais parecidas com `objetivo` (cópias), da mais para a menos útil."""
    alvo_plain = _plain(objetivo)
    alvo = _tokens(objetivo)
    if not alvo:
        return []
    pontuadas = []
    with _lock:
        lista = _carregar()
    for r in lista:
        tok = _tokens_receita(r)
        comuns = alvo & tok
        citadas = sum(1 for p in r.get("palavras", []) if len(_plain(p)) >= 3 and _plain(p) in alvo_plain)
        if len(comuns) < RECEITAS_COMUNS_MIN and not citadas:
            continue
        score = _cos(alvo, tok) + min(0.45, 0.15 * citadas)
        if score < RECEITAS_SCORE_MIN:
            continue
        fiab = 0.6 + 0.4 * min(1.0, (r.get("sucessos", 0) + 1) / (r.get("usos", 0) + 1))
        pontuadas.append((score * fiab, r))
    pontuadas.sort(key=lambda x: -x[0])
    return [dict(r) for _, r in pontuadas[:n]]


def texto_para_prompt(receitas):
    if not receitas:
        return ""
    linhas = ["RECEITAS DE OBJETIVOS ANTERIORES (dicas que já funcionaram; ajudam a achar o caminho, mas podem estar "
              "desatualizadas: confira sempre com a captura):"]
    for r in receitas:
        linhas.append(f"#{r['id']} (objetivo parecido: «{str(r.get('objetivo', ''))[:80]}»)")
        linhas += [f"- {d}" for d in r.get("dicas", [])]
    texto = "\n".join(linhas)
    if len(texto) > RECEITAS_CHARS_PROMPT:
        texto = texto[:RECEITAS_CHARS_PROMPT].rsplit("\n", 1)[0]
    return texto


def _contar(ids, campo):
    ids = set(ids or [])
    if not ids:
        return
    with _lock:
        lista = _carregar()
        for r in lista:
            if r["id"] in ids:
                r[campo] = int(r.get(campo, 0)) + 1
        _salvar(lista)


def registrar_uso(ids):
    _contar(ids, "usos")


def registrar_sucesso(ids):
    _contar(ids, "sucessos")


# ---------------------------------------------------------------- aprender
def _limpar_palavras(valor):
    if not isinstance(valor, list):
        return []
    saida = []
    for p in valor:
        p = re.sub(r"\s+", " ", str(p or "")).strip().lower()[:40]
        if len(p) >= 3 and p not in saida and not _SENSIVEL.search(p):
            saida.append(p)
    return saida[:10]


def _limpar_dicas(valor):
    if not isinstance(valor, list):
        return []
    saida = []
    for d in valor:
        d = re.sub(r"\s+", " ", str(d or "")).strip()[:DICA_MAX_CHARS]
        if len(d) < 12 or _SENSIVEL.search(d) or any(_cos(_tokens(d), _tokens(x)) >= 0.75 for x in saida):
            continue
        saida.append(d)
    return saida[:6]


def _json(texto):
    if not texto:
        return None
    try:
        return json.loads(texto)
    except Exception:
        m = re.search(r"\{.*\}", str(texto), re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
    return None


def salvar_receita(objetivo, palavras, dicas):
    """Cria a receita ou funde na mais parecida. Devolve (id, dicas realmente novas)."""
    hoje = datetime.now().strftime("%Y-%m-%d")
    with _lock:
        lista = _carregar()
        alvo = _tokens(objetivo) | _tokens(" ".join(palavras))
        melhor, melhor_s = None, 0.0
        for r in lista:
            s = _parecenca_fusao(alvo, _tokens_receita(r))
            if s > melhor_s:
                melhor, melhor_s = r, s
        if melhor is not None and melhor_s >= RECEITAS_MESCLAR_MIN:
            existentes = list(melhor.get("dicas", []))
            novas = [d for d in dicas if not any(_cos(_tokens(d), _tokens(x)) >= 0.75 for x in existentes)]
            melhor["dicas"] = (novas + existentes)[:RECEITAS_DICAS_MAX]
            melhor["palavras"] = list(dict.fromkeys(list(melhor.get("palavras", [])) + palavras))[:12]
            melhor["atualizado"] = hoje
            melhor["sucessos"] = int(melhor.get("sucessos", 0)) + 1
            rid = melhor["id"]
        else:
            rid = max([r["id"] for r in lista] + [0]) + 1
            novas = list(dicas)
            lista.append({"id": rid, "criado": hoje, "atualizado": hoje, "objetivo": str(objetivo).strip()[:200],
                          "palavras": palavras, "dicas": novas[:RECEITAS_DICAS_MAX], "usos": 0, "sucessos": 1})
            while len(lista) > RECEITAS_MAX:
                candidatas = [r for r in lista if r["id"] != rid]
                lista.remove(min(candidatas, key=lambda r: (r.get("sucessos", 0), r.get("atualizado", ""))))
        _salvar(lista)
    return rid, novas


def _chamar_ia_padrao(sistema, prompt):
    from acoes.cerebro import descrever_imagem_gemini
    from acoes.monitor import MODELOS_OBJETIVO, OBJETIVO_TIMEOUT_IA
    texto, _ = descrever_imagem_gemini(None, prompt, max_tokens=1500, prompt_sistema=sistema, modelos=MODELOS_OBJETIVO,
                                       timeout=OBJETIVO_TIMEOUT_IA, thinking="low", json_resposta=True)
    return texto


def aprender(objetivo, resumo, historico, dicas_dono=(), chamar_ia=None):
    """Destila e guarda a receita de um objetivo que deu certo. Devolve a mensagem para o dono (ou None se nada novo)."""
    if len(historico) < 2 and not dicas_dono:
        return None                                     # um objetivo de 1 passo não ensina nada
    chamar_ia = chamar_ia or _chamar_ia_padrao
    prompt = (
        f"OBJETIVO: {objetivo}\n"
        f"Resultado final: {resumo}\n"
        + ("DICAS DO DONO (prioridade máxima):\n" + "\n".join(f"- {d}" for d in dicas_dono) + "\n" if dicas_dono else "")
        + "Ações do agente (com o resultado de cada uma):\n"
        + "\n".join(str(h)[:220] for h in historico[-40:])
        + "\n\nResponda com o JSON."
    )
    d = _json(chamar_ia(PROMPT_SISTEMA_RECEITA, prompt))
    if not isinstance(d, dict):
        return None
    palavras, dicas = _limpar_palavras(d.get("palavras")), _limpar_dicas(d.get("dicas"))
    if not dicas:
        return None
    rid, novas = salvar_receita(objetivo, palavras, dicas)
    if not novas:
        return None
    return (f"🧠 **Aprendi para os próximos objetivos** (receita #{rid}):\n" + "\n".join(f"- {x}" for x in novas)
            + f"\nSe alguma estiver errada: `esquece receita {rid}`.")


# ---------------------------------------------------------------- comandos do dono
def listar_texto():
    with _lock:
        lista = _carregar()
    if not lista:
        return "🧠 Ainda não aprendi nenhuma receita. Elas aparecem depois de objetivos que terminam bem."
    linhas = [f"🧠 **Receitas aprendidas** ({len(lista)}):"]
    for r in sorted(lista, key=lambda r: r["id"]):
        linhas.append(f"**#{r['id']}** «{str(r.get('objetivo', ''))[:60]}» ({r.get('sucessos', 0)} sucesso(s), usada {r.get('usos', 0)}x)")
        linhas += [f"  - {d}" for d in r.get("dicas", [])[:3]]
    linhas.append("Para apagar: `esquece receita <número>`.")
    texto = "\n".join(linhas)
    return texto if len(texto) <= 1900 else texto[:1900].rsplit("\n", 1)[0] + "\n…(lista cortada)"


def esquecer(rid):
    with _lock:
        lista = _carregar()
        restantes = [r for r in lista if r["id"] != rid]
        if len(restantes) == len(lista):
            return f"⚠️ Não achei a receita #{rid}. Veja os números com `receitas do objetivo`."
        _salvar(restantes)
    return f"🗑️ Receita #{rid} apagada."
