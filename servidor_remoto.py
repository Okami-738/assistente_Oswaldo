import hmac
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import PASTA_CONFIG

PORTA = 8765
ARQUIVO_TOKEN = os.path.join(PASTA_CONFIG, "token_remoto.txt")
MAX_TEXTO = 500
MAX_CORPO = 4096


def _carregar_token():
    """Lê o token do arquivo ou gera um novo na primeira execução."""
    if os.path.exists(ARQUIVO_TOKEN):
        with open(ARQUIVO_TOKEN, "r", encoding="utf-8") as f:
            token = f.read().strip()
        if len(token) >= 24:
            return token

    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(ARQUIVO_TOKEN), exist_ok=True)
    with open(ARQUIVO_TOKEN, "w", encoding="utf-8") as f:
        f.write(token)
    return token


def _executar_comando(texto):
    try:
        from voz import processar_comando_voz
        processar_comando_voz(texto, ia_por_padrao=True)
    except Exception as e:
        print(f"[ERRO Remoto] {e}")


class _Handler(BaseHTTPRequestHandler):
    server_version = "Oswaldo"

    def log_message(self, formato, *args):
        pass  # silencia o log padrão do http.server

    def _responder(self, codigo, corpo):
        dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def _autorizado(self):
        recebido = self.headers.get("Authorization", "").encode("utf-8")
        esperado = f"Bearer {self.server.token}".encode("utf-8")
        if hmac.compare_digest(recebido, esperado):
            return True
        time.sleep(1)  # atrasa tentativas erradas
        return False

    def do_GET(self):
        if self.path != "/ping":
            self._responder(404, {"ok": False, "erro": "não encontrado"})
            return
        if not self._autorizado():
            self._responder(401, {"ok": False, "erro": "token inválido"})
            return
        self._responder(200, {"ok": True})

    def do_POST(self):
        if self.path != "/comando":
            self._responder(404, {"ok": False, "erro": "não encontrado"})
            return
        if not self._autorizado():
            self._responder(401, {"ok": False, "erro": "token inválido"})
            return

        try:
            tamanho = int(self.headers.get("Content-Length", "0"))
            if tamanho <= 0 or tamanho > MAX_CORPO:
                raise ValueError("tamanho inválido")
            dados = json.loads(self.rfile.read(tamanho).decode("utf-8"))
            texto = str(dados.get("texto", "")).strip()
        except Exception:
            self._responder(400, {"ok": False, "erro": "corpo inválido"})
            return

        if not texto:
            self._responder(400, {"ok": False, "erro": "texto vazio"})
            return
        texto = texto[:MAX_TEXTO]

        print(f"[Remoto] Comando do celular: '{texto}'")
        threading.Thread(target=_executar_comando, args=(texto,), daemon=True).start()
        self._responder(200, {"ok": True})


def iniciar_servidor_remoto(host="0.0.0.0", porta=PORTA):
    token = _carregar_token()
    try:
        servidor = ThreadingHTTPServer((host, porta), _Handler)
    except OSError as e:
        print(f"[ERRO Remoto] Não consegui abrir a porta {porta}: {e}")
        return
    servidor.token = token
    print(f"[Remoto] Escutando na porta {porta}. Token em: {ARQUIVO_TOKEN}")
    servidor.serve_forever()
