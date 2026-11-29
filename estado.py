import threading
from config import carregar_agenda

lock_historico = threading.Lock()
lock_arquivo = threading.Lock()

BOT_CLIENT = None
BOT_LOOP = None
MEU_USER_CACHE = None
CAMERA_ATIVA = True
CAMERA_LOCK = None

CONTATOS, CIDADES_CONTATOS = carregar_agenda()