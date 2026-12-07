import os
import sys
import time
from config import PASTA_ATUAL


class LogLimitado:
    def __init__(self, caminho, max_linhas=50):
        self.caminho = caminho
        self.max_linhas = max_linhas
        self.buffer = ""

    def write(self, texto):
        self.buffer += texto
        if "\n" not in self.buffer:
            return

        partes = self.buffer.split("\n")
        self.buffer = partes.pop()
        novas_linhas = []
        for p in partes:
            if p.strip():
                novas_linhas.append(f"[{time.strftime('%H:%M:%S')}] {p}\n")
            else:
                novas_linhas.append("\n")

        try:
            if os.path.exists(self.caminho):
                with open(self.caminho, "r", encoding="utf-8", errors="replace") as f:
                    linhas = f.readlines()
            else:
                linhas = []

            linhas.extend(novas_linhas)
            if len(linhas) > self.max_linhas:
                linhas = linhas[-self.max_linhas:]

            with open(self.caminho, "w", encoding="utf-8") as f:
                f.writelines(linhas)
        except Exception:
            pass

    def flush(self):
        pass


sys.stdout = LogLimitado(os.path.join(PASTA_ATUAL, "oswaldo.log"), max_linhas=150)
sys.stderr = sys.stdout