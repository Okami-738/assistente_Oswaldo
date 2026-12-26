import threading
from config import carregar_agenda, carregar_permissoes_musica, carregar_permissoes_luz
import time
import threading
from config import carregar_agenda, carregar_permissoes_musica, carregar_permissoes_luz

lock_historico = threading.Lock()
lock_arquivo = threading.Lock()

BOT_CLIENT = None
PAINEL = None             # função que mostra uma mensagem no painel
PAINEL_ANDAMENTO = None   # função que atualiza a linha de andamento
DISCORD_ATIVO = True
BOT_LOOP = None
MEU_USER_CACHE = None
CAMERA_ATIVA = True
IA_ATIVA = True
MODO_WEB = False
CAMERA_LOCK = None

CONTATOS, CIDADES_CONTATOS = carregar_agenda()
PERMISSOES_MUSICA = carregar_permissoes_musica()
PERMISSOES_LUZ = carregar_permissoes_luz()

# --- Resultados recentes, para "manda isso pro N/A" ---
RESULTADOS_TTL = 30 * 60        # segundos que um resultado fica guardado
_RESULTADOS = {}
_lock_resultados = threading.Lock()


def guardar_resultado(chave, tipo, dados):
    with _lock_resultados:
        _RESULTADOS[chave] = {"tipo": tipo, "dados": dados, "quando": time.time()}


def pegar_resultado(chave):
    with _lock_resultados:
        item = _RESULTADOS.get(chave)
        if item and time.time() - item["quando"] > RESULTADOS_TTL:
            del _RESULTADOS[chave]
            return None
        return item

import threading

_aut_lock = threading.Lock()
_AUTORIZACOES = []   # pedidos aguardando s/n; o mais recente fica no fim


def registrar_autorizacao(callback):
    """Registra um pedido aguardando s/n. callback(aceitou: bool) pode devolver um texto para avisar o dono.
    Devolve um token para remover_autorizacao()."""
    token = object()
    with _aut_lock:
        _AUTORIZACOES.append((token, callback))
    return token


def remover_autorizacao(token):
    with _aut_lock:
        _AUTORIZACOES[:] = [(t, cb) for t, cb in _AUTORIZACOES if t is not token]


def tem_autorizacao_pendente():
    with _aut_lock:
        return bool(_AUTORIZACOES)


def responder_autorizacao(aceitou):
    """Responde o pedido mais recente. Devolve (havia_pedido, texto_para_o_dono_ou_None)."""
    with _aut_lock:
        if not _AUTORIZACOES:
            return False, None
        _, callback = _AUTORIZACOES.pop()
    try:
        return True, callback(aceitou)
    except Exception as e:
        print(f"[ERRO Autorização] {e}")
        return True, None