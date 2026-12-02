import threading
from config import carregar_agenda, carregar_permissoes_musica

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