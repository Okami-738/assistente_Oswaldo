import threading
from config import carregar_agenda, carregar_permissoes_musica, carregar_permissoes_luz
import time
import threading
from config import carregar_agenda, carregar_permissoes_musica, carregar_permissoes_luz

lock_historico = threading.Lock()
lock_arquivo = threading.Lock()

BOT_CLIENT = None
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