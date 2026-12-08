import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from config import PASTA_CONFIG

ARQUIVO_USO = os.path.join(PASTA_CONFIG, "uso_gemini.json")
LIMITE_DIARIO = 500          # por chave e por modelo
COOLDOWN_PADRAO = 60         # segundos, para limite por minuto

_lock = threading.Lock()
_cooldown = {}               # (idx, modelo) -> instante em que volta a valer
_cooldown_modelo = {}        # modelo -> instante em que volta a valer (503/timeout valem para todas as chaves)


def _dia_pacifico():
    # A cota diária do Google zera à meia-noite do horário do Pacífico.
    try:
        from zoneinfo import ZoneInfo
        fuso = ZoneInfo("America/Los_Angeles")
    except Exception:
        fuso = timezone(timedelta(hours=-8))
    return datetime.now(fuso).strftime("%Y-%m-%d")


def _carregar():
    try:
        with open(ARQUIVO_USO, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        dados = {}
    hoje = _dia_pacifico()
    if dados.get("dia") != hoje:
        dados = {"dia": hoje, "uso": {}}
    dados.setdefault("uso", {})
    return dados


def _salvar(dados):
    try:
        with open(ARQUIVO_USO, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[AVISO uso_gemini]: {e}")


def _k(idx, modelo):
    return f"{idx}|{modelo}"


def uso(idx, modelo):
    with _lock:
        return _carregar()["uso"].get(_k(idx, modelo), 0)


def combinacoes(chaves, modelos):
    """Ordem: modelo 1 em todas as chaves, depois modelo 2 em todas as chaves."""
    agora = time.time()
    saida = []
    with _lock:
        dados = _carregar()
        for modelo in modelos:
            if _cooldown_modelo.get(modelo, 0) > agora:
                continue
            for idx, chave in enumerate(chaves):
                if dados["uso"].get(_k(idx, modelo), 0) >= LIMITE_DIARIO:
                    continue
                if _cooldown.get((idx, modelo), 0) > agora:
                    continue
                saida.append((idx, chave, modelo))
    return saida


def registrar_uso(idx, modelo):
    with _lock:
        dados = _carregar()
        k = _k(idx, modelo)
        dados["uso"][k] = dados["uso"].get(k, 0) + 1
        _salvar(dados)


def marcar_esgotado(idx, modelo):
    with _lock:
        dados = _carregar()
        dados["uso"][_k(idx, modelo)] = LIMITE_DIARIO
        _salvar(dados)


def marcar_cooldown(idx, modelo, segundos=COOLDOWN_PADRAO):
    with _lock:
        _cooldown[(idx, modelo)] = time.time() + segundos


def marcar_cooldown_modelo(modelo, segundos=30):
    """503/timeout é o modelo sobrecarregado, não a chave: pula o modelo inteiro por um tempo."""
    with _lock:
        _cooldown_modelo[modelo] = time.time() + segundos
