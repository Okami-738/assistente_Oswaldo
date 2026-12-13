"""Memória de longo prazo do Oswaldo.

- Cada interação entra numa fila por sessão. A extração roda em LOTE (a cada LOTE_MAX interações ou
  depois de OCIOSO_SEG segundos sem mensagens), com a conversa inteira como contexto.
- Fatos têm metadados (tipo, fonte, data, validade). Validade, deduplicação e limite ficam no código,
  não no modelo.
- Além das pessoas existem duas entidades: "oswaldo" (sobre ele mesmo) e "geral" (notas e notícias).
- Todo mundo enxerga todas as memórias (montar_blocos_prompt).
"""
import difflib
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta

import requests

import estado
from acoes import gemini_chaves
from config import (
    ARQUIVO_MEMORIA,
    GEMINI_API_KEY,
    GEMINI_API_KEYS,
    MEU_USUARIO_ID,
    PASTA_HISTORICO,
)

# ---------------------------------------------------------------------------------------------
# AJUSTES
# ---------------------------------------------------------------------------------------------
MODELOS_MEMORIA = ["gemini-3.5-flash-lite"]   # só estes modelos; sem Ollama e sem 3.1
LOTE_MAX = 8            # processa assim que juntar tantas interações da mesma sessão
OCIOSO_SEG = 300        # ...ou depois de tanto tempo sem mensagens nessa sessão
RETRY_SEG = 600         # se a extração falhar, tenta de novo depois disso
MAX_TENTATIVAS = 3
MIN_CHARS = 8           # mensagens menores que isso nem entram na fila
RECUPERACAO_SEG = 60    # ao iniciar, quanto esperar antes de processar a fila que sobrou

CHAVE_OSWALDO = "oswaldo"
CHAVE_GERAL = "geral"
MAX_FATOS = {"pessoa": 40, CHAVE_OSWALDO: 30, CHAVE_GERAL: 40}
# Pessoas ISOLADAS (privacidade): a memória delas só aparece nas conversas com elas mesmas e com o dono,
# e elas só enxergam a própria memória. Use o nome do contato (como no contatos.json).
# Também vale pôr "privado": true dentro do arquivo da pessoa, sem mexer aqui.
PESSOAS_PRIVADAS = ["kamilly", "akane"]
LIMITE_PROMPT_GERAL = 20   # quantas notas gerais (as mais recentes) entram no prompt de conversa

TIPOS = ["perfil", "gosto", "relacao", "piada", "evento", "noticia", "info"]
VALIDADE_PADRAO = {"evento": 7, "noticia": 30}   # dias; os outros tipos não expiram
# quem sai primeiro quando passa do limite (menor = sai antes)
PESO_TIPO = {"evento": 1, "noticia": 1, "piada": 2, "legado": 3, "info": 3, "gosto": 4, "perfil": 5, "relacao": 5}

PASTA_MEMORIAS = os.path.join(PASTA_HISTORICO, "memorias")   # um arquivo .json por pessoa
ARQUIVO_FILA = os.path.join(PASTA_HISTORICO, "fila_memoria.json")
_CHAVES_GEMINI = [k for k in (GEMINI_API_KEYS or [GEMINI_API_KEY]) if k]

_lock_arquivo = threading.RLock()   # memorias.json
_lock_fila = threading.Lock()       # fila e timers
_lock_extracao = threading.Lock()   # uma extração por vez (cota e arquivo)
_caminhos = {}   # chave -> caminho do arquivo (mesmo que você renomeie o arquivo, ele continua sendo o dono)
_avisados = set()   # arquivos quebrados já avisados no log (evita repetir a cada mensagem)
_fila = {}      # sessao -> [interações]
_timers = {}    # sessao -> Timer

ESQUEMA = {
    "type": "OBJECT",
    "properties": {
        "adicionar": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "pessoa": {"type": "STRING"},
                    "texto": {"type": "STRING"},
                    "tipo": {"type": "STRING", "enum": TIPOS},
                    "fonte": {"type": "STRING", "enum": ["proprio", "terceiro"]},
                    "por": {"type": "STRING"},
                    "validade_dias": {"type": "INTEGER"},
                },
                "required": ["pessoa", "texto", "tipo"],
            },
        },
        "remover": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "pessoa": {"type": "STRING"},
                    "numero": {"type": "INTEGER"},
                },
                "required": ["pessoa", "numero"],
            },
        },
    },
    "required": ["adicionar", "remover"],
}

PROMPT_EXTRACAO = """
Você mantém a memória de longo prazo do assistente Oswaldo, um bot de Discord de um grupo de amigos.
Você receberá: a data de hoje, as pessoas conhecidas, as memórias atuais (numeradas) e uma CONVERSA recente em ordem cronológica.
Extraia só o que vale lembrar e responda no formato JSON pedido.

ONDE SALVAR (campo "pessoa": use EXATAMENTE um dos nomes da lista de pessoas conhecidas):
- Uma pessoa: fatos sobre ela.
- "Oswaldo": coisas sobre o próprio Oswaldo — como foi criado, como chamam ele, apelidos dele, combinados sobre o que ele deve ou não fazer, o que as pessoas acham dele, o que ele próprio disse de relevante sobre si.
- "Geral": informações gerais úteis e notícias importantes que foram conversadas (acontecimentos, lançamentos, eventos, decisões do grupo).

TIPOS (campo "tipo"):
- perfil: nome, apelidos, idade, cidade, profissão, estudos, rotina, características, equipamentos.
- gosto: preferências, hobbies, favoritos, o que não gosta.
- relacao: relações entre pessoas, combinados, apelidos dados, projetos e metas.
- piada: brincadeiras, zoeiras e provocações do grupo. Podem ser salvas, mas SEMPRE com tipo "piada" (nunca como perfil ou gosto) e escritas como brincadeira (ex.: "o grupo zoa o fulano por gostar de Roblox").
- evento: algo passageiro que ainda pode importar por alguns dias (ex.: "vai viajar no sábado"). Informe "validade_dias".
- noticia: notícia importante conversada (pessoa "Geral"). Informe "validade_dias" (padrão 30).
- info: informação geral útil e duradoura (pessoa "Geral" ou "Oswaldo").

NÃO SALVE:
- Pedidos de ação ao assistente (ligar ou apagar a luz, tocar música, tirar print ou foto, abrir programa, monitorar a tela, lembretes) nem o resultado deles.
- Saudações, perguntas pontuais, conversa sem informação nova.
- Suposições que ninguém afirmou. Se estiver em dúvida, não salve.
- Qualquer fato que já esteja nas memórias atuais, mesmo com outras palavras.

ATRIBUIÇÃO:
- Quem fala de si mesmo (eu, meu, moro, gosto...) → fonte "proprio", na pessoa que falou.
- Se alguém fala de OUTRA pessoa citando o nome → salve na pessoa citada, fonte "terceiro" e "por" = quem disse. "ele", "seu dono", "o Gustavo", "o Okami" = "Okami / Gustavo".
- Se o assunto é o próprio Oswaldo → pessoa "Oswaldo".

ESTILO: frase curta (até ~140 caracteres), em terceira pessoa. Prefira poucos fatos de qualidade: no máximo 8 por conversa.

REMOÇÃO: use "remover" (pessoa + número da memória atual) só quando um fato antigo foi claramente corrigido, desmentido ou substituído por um novo.
Se nada vale salvar: {"adicionar": [], "remover": []}.
""".strip()


# ---------------------------------------------------------------------------------------------
# UTILIDADES
# ---------------------------------------------------------------------------------------------
def _hoje():
    return datetime.now().strftime("%Y-%m-%d")


def _data_curta(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m")
    except Exception:
        return ""


def _norm(texto):
    texto = unicodedata.normalize("NFKD", str(texto).lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^a-z0-9 ]+", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def _parecidos(a, b):
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if difflib.SequenceMatcher(None, na, nb).ratio() >= 0.85:
        return True
    pa, pb = set(na.split()), set(nb.split())
    return len(pa & pb) / max(1, len(pa | pb)) >= 0.8


def _fato(obj):
    """Aceita o formato antigo (string) e o novo (dict) e devolve sempre um dict completo."""
    if isinstance(obj, str):
        texto = obj.strip()
        return {"texto": texto, "tipo": "legado", "fonte": "proprio", "criado": None, "expira": None} if texto else None
    if isinstance(obj, dict) and str(obj.get("texto", "")).strip():
        return {
            "texto": str(obj["texto"]).strip(),
            "tipo": obj.get("tipo") if obj.get("tipo") in TIPOS else "legado",
            "fonte": "terceiro" if obj.get("fonte") == "terceiro" else "proprio",
            "por": obj.get("por") or None,
            "criado": obj.get("criado"),
            "expira": obj.get("expira"),
        }
    return None


def _expirado(f):
    return bool(f.get("expira")) and f["expira"] < _hoje()


def _fatos_validos(entidade):
    """Fatos de uma entrada do memorias.json, já normalizados e sem os expirados."""
    if not isinstance(entidade, dict):
        return []
    fatos = [_fato(x) for x in entidade.get("fatos", [])]
    return [f for f in fatos if f and not _expirado(f)]


def _rotulo(f):
    partes = []
    if f["tipo"] == "piada":
        partes.append("piada")
    elif f["tipo"] == "evento":
        partes.append(f"evento {_data_curta(f.get('criado'))}".strip())
    elif f["tipo"] == "noticia":
        partes.append(f"notícia {_data_curta(f.get('criado'))}".strip())
    if f.get("fonte") == "terceiro" and f.get("por"):
        partes.append(f"segundo {f['por']}")
    return f"[{', '.join(partes)}] " if partes else ""


def _linha(f):
    return f"{_rotulo(f)}{f['texto']}"


def _limite(chave):
    return MAX_FATOS.get(chave, MAX_FATOS["pessoa"])


def _podar(fatos, limite):
    """Tira expirados e, se ainda passar do limite, remove primeiro os de menor peso e mais antigos."""
    vivos = [f for f in fatos if not _expirado(f)]
    while len(vivos) > limite:
        i = min(
            range(len(vivos)),
            key=lambda k: (PESO_TIPO.get(vivos[k]["tipo"], 3), vivos[k].get("criado") or "0000-00-00", k),
        )
        vivos.pop(i)
    return vivos


# ---------------------------------------------------------------------------------------------
# ARQUIVO
# ---------------------------------------------------------------------------------------------
def _slug(nome):
    base = _norm(nome).replace(" ", "_")
    return base or "pessoa"


def _json_tolerante(bruto):
    """JSON que tolera vírgula sobrando (erro comum de edição manual)."""
    try:
        return json.loads(bruto)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([\]}])", r"\1", bruto))


def _arquivos_da_pasta():
    if not os.path.isdir(PASTA_MEMORIAS):
        return []
    return sorted(
        n for n in os.listdir(PASTA_MEMORIAS)
        if n.lower().endswith(".json") and not n.startswith("_")
    )


def _chave_do_arquivo(dados, stem, slugs):
    """Quem é o dono do arquivo: campo "id"; senão o nome do arquivo (oswaldo, geral ou nome de contato)."""
    ident = str(dados.get("id") or "").strip()
    if ident:
        return ident
    if stem in (CHAVE_OSWALDO, CHAVE_GERAL):
        return stem
    return slugs.get(stem, stem)


def _carregar(estrito=False):
    """Lê todos os arquivos da pasta e devolve {chave: entidade}.
    estrito=True: se algum arquivo estiver com JSON inválido, levanta erro (nada é sobrescrito)."""
    with _lock_arquivo:
        _migrar_se_preciso()
        memorias = {}
        _caminhos.clear()
        slugs = {_slug(n): str(u) for n, u in estado.CONTATOS.items()}

        for nome_arq in _arquivos_da_pasta():
            caminho = os.path.join(PASTA_MEMORIAS, nome_arq)
            try:
                with open(caminho, "r", encoding="utf-8") as f:
                    bruto = f.read()
                dados = _json_tolerante(bruto) if bruto.strip() else {}
                if not isinstance(dados, dict):
                    raise ValueError("o conteúdo não é um objeto JSON")
            except Exception as e:
                if estrito:
                    raise ValueError(f"o arquivo memorias/{nome_arq} está com JSON inválido ({e})")
                if caminho not in _avisados:
                    _avisados.add(caminho)
                    print(f"[AVISO Memória]: ignorando memorias/{nome_arq} (JSON inválido: {e})")
                continue

            _avisados.discard(caminho)
            chave = _chave_do_arquivo(dados, os.path.splitext(nome_arq)[0].lower(), slugs)
            if chave in memorias:
                print(f"[AVISO Memória]: {nome_arq} repete o id {chave}; usando o último arquivo.")
            dados["id"] = chave
            if not isinstance(dados.get("fatos"), list):
                dados["fatos"] = []
            _caminhos[chave] = caminho
            memorias[chave] = dados
        return memorias


def _gravar_json(caminho, dados):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=4)
    os.replace(tmp, caminho)


def _fato_para_json(f):
    """Forma mais enxuta possível: fato antigo sem metadados vira uma string simples."""
    if f["tipo"] == "legado" and not f.get("criado") and not f.get("expira") and not f.get("por") and f.get("fonte") != "terceiro":
        return f["texto"]
    saida = {"texto": f["texto"], "tipo": f["tipo"]}
    if f.get("fonte") == "terceiro":
        saida["fonte"] = "terceiro"
    for campo in ("por", "criado", "expira"):
        if f.get(campo):
            saida[campo] = f[campo]
    return saida


def _serializar(chave, entidade):
    """Texto do arquivo: cabeçalho indentado e UM fato por linha (fácil de editar na mão)."""
    cab = {"id": chave}
    cab["nome"] = entidade.get("nome") or _nome_da_chave(chave, {})
    cab["papel"] = entidade.get("papel") or _papel(chave)
    for k, v in entidade.items():          # preserva campos extras que você tenha acrescentado
        if k not in ("id", "nome", "papel", "fatos") and v is not None:
            cab[k] = v
    linhas = ["{"]
    for k, v in cab.items():
        linhas.append(f"    {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)},")
    fatos = [_fato(x) for x in entidade.get("fatos", [])]
    itens = [json.dumps(_fato_para_json(f), ensure_ascii=False) for f in fatos if f]
    if itens:
        linhas.append('    "fatos": [')
        linhas.append(",\n".join(f"        {i}" for i in itens))
        linhas.append("    ]")
    else:
        linhas.append('    "fatos": []')
    linhas.append("}")
    return "\n".join(linhas) + "\n"


def _caminho_livre(chave, entidade):
    """Nome de arquivo para uma entidade nova: oswaldo.json, geral.json ou o nome da pessoa."""
    if chave in (CHAVE_OSWALDO, CHAVE_GERAL):
        base = chave
    else:
        base = _slug(entidade.get("nome") or _nome_da_chave(chave, {}))
    candidato = os.path.join(PASTA_MEMORIAS, f"{base}.json")
    n = 0
    while os.path.exists(candidato) or candidato in _caminhos.values():
        n += 1
        sufixo = str(chave)[-4:] if n == 1 else f"{str(chave)[-4:]}_{n}"
        candidato = os.path.join(PASTA_MEMORIAS, f"{base}_{sufixo}.json")
    return candidato


def _salvar(memorias, chaves=None):
    """Grava só as entidades pedidas (padrão: todas), cada uma no seu arquivo."""
    with _lock_arquivo:
        os.makedirs(PASTA_MEMORIAS, exist_ok=True)
        for chave in (list(memorias) if chaves is None else list(chaves)):
            entidade = memorias.get(chave)
            if entidade is None:
                continue
            caminho = _caminhos.get(chave) or _caminho_livre(chave, entidade)
            tmp = caminho + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(_serializar(chave, entidade))
            os.replace(tmp, caminho)
            _caminhos[chave] = caminho


def _migrar_se_preciso():
    """Se ainda existir o memorias.json antigo e a pasta nova estiver vazia, divide em um arquivo por pessoa.
    O original não é apagado: vira memorias.json.migrado.bak."""
    if not os.path.exists(ARQUIVO_MEMORIA) or _arquivos_da_pasta():
        return
    try:
        with open(ARQUIVO_MEMORIA, "r", encoding="utf-8") as f:
            bruto = f.read()
        antigo = _json_tolerante(bruto) if bruto.strip() else {}
        if not isinstance(antigo, dict):
            raise ValueError("formato inesperado")
    except Exception as e:
        print(f"[AVISO Memória]: não consegui migrar o memorias.json antigo ({e})")
        return

    entidades = {str(k): v for k, v in antigo.items() if isinstance(v, dict)}
    _caminhos.clear()
    _salvar(entidades)

    destino = ARQUIVO_MEMORIA + ".migrado.bak"
    if os.path.exists(destino):
        destino = f"{ARQUIVO_MEMORIA}.{datetime.now().strftime('%Y%m%d%H%M%S')}.migrado.bak"
    os.replace(ARQUIVO_MEMORIA, destino)
    print(f"[Memória] {len(entidades)} entrada(s) migradas para {PASTA_MEMORIAS}; original guardado em {destino}")


# ---------------------------------------------------------------------------------------------
# NOMES
# ---------------------------------------------------------------------------------------------
def _nome_dono(memorias):
    return memorias.get(str(MEU_USUARIO_ID), {}).get("nome") or "Okami / Gustavo"


def _mapa_nomes(memorias):
    """nome (minúsculo) -> chave do memorias.json. Inclui apelidos do dono, "oswaldo" e "geral"."""
    mapa = {}
    dono = str(MEU_USUARIO_ID)
    for alias in (_nome_dono(memorias), "okami / gustavo", "okami", "gustavo", "dono"):
        mapa.setdefault(alias.lower(), dono)
    for nome, uid in estado.CONTATOS.items():
        uid = str(uid)
        if uid == dono:
            continue
        mapa.setdefault(str(memorias.get(uid, {}).get("nome") or nome).lower(), uid)
        mapa.setdefault(str(nome).lower(), uid)
    mapa["oswaldo"] = CHAVE_OSWALDO
    mapa["geral"] = CHAVE_GERAL
    return mapa


def _nome_da_chave(chave, memorias):
    if chave == CHAVE_OSWALDO:
        return "Oswaldo"
    if chave == CHAVE_GERAL:
        return "Geral"
    if chave == str(MEU_USUARIO_ID):
        return _nome_dono(memorias)
    nome = memorias.get(chave, {}).get("nome")
    if nome:
        return nome
    for n, uid in estado.CONTATOS.items():
        if str(uid) == chave:
            return n
    return chave


def _papel(chave):
    if chave == CHAVE_OSWALDO:
        return "assistente"
    if chave == CHAVE_GERAL:
        return "geral"
    return "dono" if chave == str(MEU_USUARIO_ID) else "contato"


def _privados(memorias):
    """Chaves (ids) das pessoas isoladas. O dono nunca é isolado."""
    alvos = {_slug(n) for n in PESSOAS_PRIVADAS}
    chaves = set()
    for nome, uid in estado.CONTATOS.items():
        if _slug(nome) in alvos:
            chaves.add(str(uid))
    for chave, ent in memorias.items():
        if ent.get("privado") is True or _slug(ent.get("nome") or "") in alvos:
            chaves.add(chave)
    chaves.discard(str(MEU_USUARIO_ID))
    chaves.discard(CHAVE_OSWALDO)
    chaves.discard(CHAVE_GERAL)
    return chaves


def _visivel_no_lote(chave, autores, privados):
    """Em uma extração: o que o modelo pode enxergar/alterar a partir de quem está falando."""
    isolados_falando = autores & privados
    if isolados_falando:                      # pessoa isolada falando: só ela mesma
        return chave in isolados_falando
    if chave in privados:                     # outra pessoa falando: só o dono pode mexer nela
        return str(MEU_USUARIO_ID) in autores
    return True


# ---------------------------------------------------------------------------------------------
# PROMPT DE CONVERSA (todo mundo vê tudo, menos as pessoas isoladas)
# ---------------------------------------------------------------------------------------------
def montar_blocos_prompt(user_id, nome_exibicao, eh_dono):
    """Blocos de texto com as memórias, para entrar no prompt de sistema da conversa."""
    if _lock_arquivo.acquire(timeout=2):   # não trava a conversa se a extração estiver gravando
        try:
            memorias = _carregar()
        finally:
            _lock_arquivo.release()
    else:
        memorias = _carregar()

    chave = str(user_id)
    privados = _privados(memorias)
    blocos = []

    proprios = _fatos_validos(memorias.get(chave))
    if proprios:
        blocos.append(f"Memória sobre {nome_exibicao}:\n" + "\n".join(f"- {_linha(f)}" for f in proprios))
    else:
        blocos.append(f"Memória sobre {nome_exibicao}: nenhuma informação salva ainda.")

    if chave in privados:      # pessoa isolada: só a própria memória (nada dos outros, de Oswaldo ou Geral)
        return blocos

    outros = []
    for k, dados in memorias.items():
        if k in (chave, CHAVE_OSWALDO, CHAVE_GERAL):
            continue
        if k in privados and not eh_dono:    # pessoa isolada: só o dono enxerga
            continue
        fatos = _fatos_validos(dados)
        if fatos:
            outros.append(f"- {_nome_da_chave(k, memorias)}: " + "; ".join(_linha(f) for f in fatos))
    if outros:
        titulo = "Memórias sobre seus contatos:" if eh_dono else "Memórias sobre o dono e outros contatos:"
        blocos.append(f"{titulo}\n" + "\n".join(outros))

    sobre_ele = _fatos_validos(memorias.get(CHAVE_OSWALDO))
    if sobre_ele:
        blocos.append("Sobre você (Oswaldo), o que já foi dito ou combinado a seu respeito:\n"
                      + "\n".join(f"- {_linha(f)}" for f in sobre_ele))

    geral = _fatos_validos(memorias.get(CHAVE_GERAL))[-LIMITE_PROMPT_GERAL:]
    if geral:
        blocos.append("Notas gerais e notícias já conversadas (podem estar desatualizadas):\n"
                      + "\n".join(f"- {_linha(f)}" for f in geral))
    return blocos


# ---------------------------------------------------------------------------------------------
# FILA EM LOTE
# ---------------------------------------------------------------------------------------------
def _salvar_fila_locked():
    try:
        _gravar_json(ARQUIVO_FILA, _fila)
    except Exception as e:
        print(f"[AVISO Memória]: não consegui salvar a fila ({e})")


def _agendar(sessao, segundos):
    with _lock_fila:
        antigo = _timers.pop(sessao, None)
        if antigo:
            antigo.cancel()
        t = threading.Timer(segundos, _processar_sessao, args=(sessao,))
        t.daemon = True
        _timers[sessao] = t
        t.start()


def registrar_interacao(sessao, user_id, nome_pessoa, texto, resposta):
    """Chamada depois de cada resposta. Só enfileira; a IA só é chamada quando o lote fecha."""
    texto = (texto or "").strip()
    if len(texto) < MIN_CHARS or texto.startswith("!"):
        return

    entrada = {
        "uid": str(user_id),
        "nome": nome_pessoa or "",
        "texto": texto[:600],
        "resposta": (resposta or "")[:400],
        "ts": time.time(),
        "tentativas": 0,
    }
    with _lock_fila:
        _fila.setdefault(sessao, []).append(entrada)
        cheia = len(_fila[sessao]) >= LOTE_MAX
        _salvar_fila_locked()

    if cheia:
        threading.Thread(target=_processar_sessao, args=(sessao,), daemon=True).start()
    else:
        _agendar(sessao, OCIOSO_SEG)


def _processar_sessao(sessao):
    with _lock_fila:
        lote = _fila.pop(sessao, [])
        timer = _timers.pop(sessao, None)
        if timer is not None and timer is not threading.current_thread():
            timer.cancel()
        _salvar_fila_locked()
    if not lote:
        return

    with _lock_extracao:
        ok = _extrair_e_aplicar(lote)

    if not ok:
        for e in lote:
            e["tentativas"] = e.get("tentativas", 0) + 1
        lote = [e for e in lote if e["tentativas"] < MAX_TENTATIVAS]
        if lote:
            with _lock_fila:
                _fila[sessao] = lote + _fila.get(sessao, [])
                _salvar_fila_locked()
            _agendar(sessao, RETRY_SEG)


def processar_tudo_agora():
    """Fecha todos os lotes pendentes (útil antes de reiniciar o Oswaldo)."""
    with _lock_fila:
        sessoes = list(_fila.keys())
    for s in sessoes:
        _processar_sessao(s)


def _iniciar():
    """Recupera a fila salva (o Oswaldo reinicia bastante) e agenda o processamento."""
    try:
        if os.path.exists(ARQUIVO_FILA):
            with open(ARQUIVO_FILA, "r", encoding="utf-8") as f:
                salvo = json.load(f)
            if isinstance(salvo, dict):
                for sessao, itens in salvo.items():
                    if isinstance(itens, list) and itens:
                        _fila[sessao] = itens
    except Exception as e:
        print(f"[AVISO Memória]: não consegui recuperar a fila ({e})")
    for sessao in list(_fila):
        _agendar(sessao, RECUPERACAO_SEG)


# ---------------------------------------------------------------------------------------------
# EXTRAÇÃO
# ---------------------------------------------------------------------------------------------
def _chamar_extracao(entrada):
    """Gemini com saída JSON estruturada, só nos modelos de MODELOS_MEMORIA. Devolve dict ou None."""
    payload = {
        "systemInstruction": {"parts": [{"text": PROMPT_EXTRACAO}]},
        "contents": [{"role": "user", "parts": [{"text": entrada}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
            "responseSchema": ESQUEMA,
        },
    }
    combos = gemini_chaves.combinacoes(_CHAVES_GEMINI, MODELOS_MEMORIA)
    for i, (idx, chave, modelo) in enumerate(combos):
        if gemini_chaves.pular_por_pausa(modelo, combos[i + 1:]):
            continue                     # esse modelo deu timeout há pouco: vai para o próximo modelo em vez de gastar outro timeout na outra chave dele
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                headers={"Content-Type": "application/json", "x-goog-api-key": chave},
                json=payload,
                timeout=40,
            )
            resp.raise_for_status()
            gemini_chaves.registrar_uso(idx, modelo)
            partes = resp.json()["candidates"][0]["content"]["parts"]
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought")).strip()
            return json.loads(texto)
        except Exception as e:
            resp = getattr(e, "response", None)
            status = resp.status_code if resp is not None else None
            if status == 429:
                if "PerDay" in (resp.text or ""):
                    gemini_chaves.marcar_esgotado(idx, modelo)
                else:
                    gemini_chaves.marcar_cooldown(idx, modelo)
            elif isinstance(e, requests.exceptions.Timeout):
                gemini_chaves.pausar_modelo(modelo)          # servidor do modelo lento: tira ele do rodízio por uns minutos
            elif status in (500, 502, 503, 504):
                gemini_chaves.marcar_cooldown(idx, modelo, 15)
            print(f"[AVISO Memória Gemini ({modelo}, chave {idx + 1})]: {e}")
    return None


def _montar_entrada(lote, memorias, mapa):
    """Texto enviado ao modelo + referências (pessoa, número) -> texto, para a remoção por número."""
    envolvidos = []   # chaves, sem repetir
    autores = {e["uid"] for e in lote}
    privados = _privados(memorias)

    def _add(chave):
        if chave and chave not in envolvidos and _visivel_no_lote(chave, autores, privados):
            envolvidos.append(chave)

    _add(str(MEU_USUARIO_ID))
    linhas = []
    for e in lote:
        _add(e["uid"])
        quando = datetime.fromtimestamp(e["ts"]).strftime("%H:%M")
        nome = e.get("nome") or _nome_da_chave(e["uid"], memorias)
        linhas.append(f"[{quando}] {nome}: {e['texto']}")
        if e.get("resposta"):
            linhas.append(f"[{quando}] Oswaldo: {e['resposta']}")
    conversa = "\n".join(linhas)

    conversa_norm = _norm(conversa)
    for nome, chave in mapa.items():
        if len(nome) >= 3 and re.search(rf"\b{re.escape(_norm(nome))}\b", conversa_norm):
            _add(chave)
    _add(CHAVE_OSWALDO)
    _add(CHAVE_GERAL)

    refs = {}
    secoes = []
    for chave in envolvidos:
        fatos = _fatos_validos(memorias.get(chave))
        if chave == CHAVE_GERAL:
            fatos = fatos[-LIMITE_PROMPT_GERAL:]
        refs[chave] = {i: f["texto"] for i, f in enumerate(fatos, 1)}
        corpo = "\n".join(f"{i}. {_linha(f)}" for i, f in enumerate(fatos, 1)) or "(nada salvo)"
        secoes.append(f"## {_nome_da_chave(chave, memorias)}\n{corpo}")

    candidatos = [(_nome_dono(memorias), str(MEU_USUARIO_ID))]
    for nome, uid in estado.CONTATOS.items():
        if str(uid) != str(MEU_USUARIO_ID) and all(nome != n for n, _ in candidatos):
            candidatos.append((nome, str(uid)))
    candidatos += [("Oswaldo", CHAVE_OSWALDO), ("Geral", CHAVE_GERAL)]
    nomes_validos = [n for n, k in candidatos if _visivel_no_lote(k, autores, privados)]

    entrada = (
        f"Data de hoje: {datetime.now().strftime('%d/%m/%Y')}\n"
        f"Pessoas conhecidas (use exatamente estes nomes em \"pessoa\"): {', '.join(nomes_validos)}\n\n"
        f"Memórias atuais (NÃO repita):\n" + "\n\n".join(secoes) + "\n\n"
        f"Conversa:\n{conversa}"
    )
    return entrada, refs


def _aplicar(resultado, memorias, mapa, refs, autores=frozenset()):
    """Aplica o resultado do modelo nas memórias (em memória). Devolve o conjunto de chaves alteradas."""
    hoje = datetime.now()
    afetados = set()
    adicionados = removidos = bloqueados = 0
    privados = _privados(memorias)
    autores = set(autores)

    for item in resultado.get("remover") or []:
        if not isinstance(item, dict):
            continue
        chave = mapa.get(str(item.get("pessoa", "")).strip().lower())
        alvo = refs.get(chave, {}).get(item.get("numero"))
        if not chave or not alvo or chave not in memorias:
            continue
        if not _visivel_no_lote(chave, autores, privados):
            bloqueados += 1
            continue
        fatos = [_fato(x) for x in memorias[chave].get("fatos", [])]
        fatos = [f for f in fatos if f]
        restantes = [f for f in fatos if _norm(f["texto"]) != _norm(alvo)]
        if len(restantes) != len(fatos):
            memorias[chave]["fatos"] = restantes
            afetados.add(chave)
            removidos += len(fatos) - len(restantes)

    for item in resultado.get("adicionar") or []:
        if not isinstance(item, dict):
            continue
        chave = mapa.get(str(item.get("pessoa", "")).strip().lower())
        texto = str(item.get("texto", "")).strip()
        if not chave or len(texto) < 4:
            print(f"[Memória] ignorado (pessoa desconhecida ou texto vazio): {item.get('pessoa')!r}")
            continue
        if not _visivel_no_lote(chave, autores, privados):
            bloqueados += 1
            continue
        texto = texto[:240]

        tipo = item.get("tipo") if item.get("tipo") in TIPOS else "info"
        fonte = "terceiro" if item.get("fonte") == "terceiro" else "proprio"
        dias = item.get("validade_dias")
        dias = max(1, min(int(dias), 365)) if isinstance(dias, int) and dias > 0 else VALIDADE_PADRAO.get(tipo)

        entidade = memorias.setdefault(
            chave, {"id": chave, "nome": _nome_da_chave(chave, memorias), "papel": _papel(chave), "fatos": []}
        )
        existentes = [f for f in (_fato(x) for x in entidade.get("fatos", [])) if f]
        if any(_parecidos(texto, e["texto"]) for e in existentes if not _expirado(e)):
            continue

        existentes.append({
            "texto": texto,
            "tipo": tipo,
            "fonte": fonte,
            "por": (str(item.get("por")).strip() or None) if fonte == "terceiro" and item.get("por") else None,
            "criado": hoje.strftime("%Y-%m-%d"),
            "expira": (hoje + timedelta(days=dias)).strftime("%Y-%m-%d") if dias else None,
        })
        entidade["fatos"] = existentes
        afetados.add(chave)
        adicionados += 1

    for chave in afetados:
        fatos = [f for f in (_fato(x) for x in memorias[chave].get("fatos", [])) if f]
        memorias[chave]["fatos"] = _podar(fatos, _limite(chave))
        memorias[chave]["atualizado_em"] = hoje.strftime("%d/%m/%Y %H:%M:%S")
        print(f"[Memória] {_nome_da_chave(chave, memorias)}: {len(memorias[chave]['fatos'])} fato(s) salvos")

    if bloqueados:
        print(f"[Memória] {bloqueados} item(ns) descartado(s) pela privacidade")
    if afetados:
        print(f"[Memória] lote aplicado: +{adicionados} / -{removidos}")
    return afetados


def _extrair_e_aplicar(lote):
    """True = lote tratado (mesmo que nada tenha sido salvo). False = falha, tentar de novo depois."""
    try:
        memorias = _carregar(estrito=True)
        mapa = _mapa_nomes(memorias)
        entrada, refs = _montar_entrada(lote, memorias, mapa)

        resultado = _chamar_extracao(entrada)
        if not isinstance(resultado, dict):
            print("[AVISO Memória]: sem resposta do modelo; vou tentar de novo mais tarde.")
            return False

        with _lock_arquivo:
            memorias = _carregar(estrito=True)   # recarrega: o arquivo pode ter sido editado no meio tempo
            afetados = _aplicar(resultado, memorias, mapa, refs, autores={e["uid"] for e in lote})
            if afetados:
                _salvar(memorias, afetados)
        return True
    except Exception as e:
        print(f"[AVISO Memória]: {e}")
        return False


_iniciar()