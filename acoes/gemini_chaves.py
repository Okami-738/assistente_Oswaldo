import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from config import PASTA_CONFIG

ARQUIVO_USO = os.path.join(PASTA_CONFIG, "uso_gemini.json")
LIMITE_DIARIO = 500          # por chave e por modelo (padrão)
LIMITES_POR_MODELO = {}      # opcional: {"nome-do-modelo": 1500} para os modelos cuja cota do Google é diferente da padrão
COOLDOWN_PADRAO = 60         # segundos, para limite por minuto
COOLDOWN_TIMEOUT_MODELO = 180  # segundos: depois de um timeout, o modelo fica de lado (se houver outro) em vez de tentar a outra chave dele
AVISO_PERCENTUAL = 80        # avisa no Discord, uma vez por dia por chave e modelo, quando o uso passar disso (e quando esgotar)

_lock = threading.Lock()
_cooldown = {}               # (idx, modelo) -> instante em que volta a valer
_pausa_modelo = {}           # modelo -> instante em que volta a valer (pausa por timeout)


def _fuso_pacifico():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Los_Angeles")
    except Exception:
        return timezone(timedelta(hours=-8))


def _dia_pacifico():
    # A cota diária do Google zera à meia-noite do horário do Pacífico.
    return datetime.now(_fuso_pacifico()).strftime("%Y-%m-%d")


def proximo_reset_local():
    """Quando a cota diária zera, no horário do PC."""
    agora = datetime.now(_fuso_pacifico())
    return (agora + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone()


def limite(modelo):
    return LIMITES_POR_MODELO.get(modelo, LIMITE_DIARIO)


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
    dados.setdefault("avisos", [])
    return dados


def _salvar(dados):
    try:
        with open(ARQUIVO_USO, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[AVISO uso_gemini]: {e}")


def _k(idx, modelo):
    return f"{idx}|{modelo}"


def _enviar_aviso(texto):
    """Manda o aviso para o dono no Discord, em segundo plano (nunca atrasa nem derruba a chamada ao Gemini)."""
    def _trabalho():
        try:
            from discord_bot import enviar_pv
            enviar_pv(texto)
        except Exception as e:
            print(f"[AVISO uso_gemini] não consegui avisar no Discord: {e}")
    threading.Thread(target=_trabalho, daemon=True).start()


def uso(idx, modelo):
    with _lock:
        return _carregar()["uso"].get(_k(idx, modelo), 0)


def combinacoes(chaves, modelos):
    """Ordem: modelo 1 em todas as chaves, depois modelo 2 em todas as chaves.
    Um modelo que deu timeout há pouco (pausar_modelo) fica de fora, desde que reste algum outro modelo disponível."""
    agora = time.time()
    saida = []
    with _lock:
        dados = _carregar()
        for modelo in modelos:
            for idx, chave in enumerate(chaves):
                if dados["uso"].get(_k(idx, modelo), 0) >= limite(modelo):
                    continue
                if _cooldown.get((idx, modelo), 0) > agora:
                    continue
                saida.append((idx, chave, modelo))
        em_pausa = {m for m, ate in _pausa_modelo.items() if ate > agora}
    livres = [c for c in saida if c[2] not in em_pausa]
    return livres or saida


def registrar_uso(idx, modelo):
    avisos = []
    with _lock:
        dados = _carregar()
        k = _k(idx, modelo)
        usado = dados["uso"].get(k, 0) + 1
        dados["uso"][k] = usado
        lim = limite(modelo)
        feitos = dados["avisos"]
        reset = proximo_reset_local().strftime("%H:%M")
        if usado >= lim and f"{k}|100" not in feitos:
            feitos += [f"{k}|100", f"{k}|80"]
            avisos.append(f"🚫 Cota do Gemini esgotada: **chave {idx + 1}** · `{modelo}` ({usado}/{lim}). "
                          f"Volta às {reset} (horário do PC); até lá uso as outras chaves e modelos. Veja tudo com `!uso`.")
        elif usado * 100 >= AVISO_PERCENTUAL * lim and f"{k}|80" not in feitos:
            feitos.append(f"{k}|80")
            avisos.append(f"⚠️ Cota do Gemini: **chave {idx + 1}** · `{modelo}` chegou a {usado}/{lim} ({usado * 100 // lim}%) hoje. "
                          f"A cota zera às {reset} (horário do PC). Veja tudo com `!uso`.")
        _salvar(dados)
    for texto in avisos:
        _enviar_aviso(texto)


def marcar_esgotado(idx, modelo):
    avisos = []
    with _lock:
        dados = _carregar()
        k = _k(idx, modelo)
        antes, lim = dados["uso"].get(k, 0), limite(modelo)
        dados["uso"][k] = lim
        if f"{k}|100" not in dados["avisos"]:
            dados["avisos"] += [f"{k}|100", f"{k}|80"]
            avisos.append(f"🚫 O Google recusou: a cota do dia da **chave {idx + 1}** · `{modelo}` acabou (meu contador marcava {antes}/{lim}). "
                          f"Volta às {proximo_reset_local():%H:%M} (horário do PC). Veja tudo com `!uso`.")
        _salvar(dados)
    for texto in avisos:
        _enviar_aviso(texto)


def marcar_cooldown(idx, modelo, segundos=COOLDOWN_PADRAO):
    with _lock:
        _cooldown[(idx, modelo)] = time.time() + segundos


def pausar_modelo(modelo, segundos=COOLDOWN_TIMEOUT_MODELO):
    """O servidor do modelo está lento (timeout): ele sai do rodízio por um tempo, se houver outro modelo."""
    with _lock:
        _pausa_modelo[modelo] = time.time() + segundos


def modelo_em_pausa(modelo):
    with _lock:
        return _pausa_modelo.get(modelo, 0) > time.time()


def pular_por_pausa(modelo, restantes):
    """True se `modelo` está em pausa E ainda sobra, na lista `restantes`, alguma combinação de outro modelo."""
    return modelo_em_pausa(modelo) and any(m != modelo for _, _, m in restantes)


def resumo_uso():
    """Texto do `!uso`: consumo de hoje por chave e modelo, pausas e quando a cota zera (nunca mostra as chaves em si)."""
    with _lock:
        dados = _carregar()
        agora = time.time()
        cooldowns, pausas = dict(_cooldown), dict(_pausa_modelo)
    reset = proximo_reset_local().strftime("%H:%M")
    por_chave = {}
    for chave, n in dados["uso"].items():
        idx_s, _, modelo = chave.partition("|")
        if idx_s.isdigit():
            por_chave.setdefault(int(idx_s), {})[modelo] = n
    if not por_chave:
        return f"📊 **Uso do Gemini hoje:** nenhuma chamada registrada ainda.\nA cota diária zera às {reset} (horário do PC)."
    linhas = [f"📊 **Uso do Gemini hoje** (a cota zera às {reset}, horário do PC)"]
    total = 0
    for idx in sorted(por_chave):
        linhas.append(f"**Chave {idx + 1}**")
        for modelo in sorted(por_chave[idx]):
            n, lim = por_chave[idx][modelo], limite(modelo)
            total += n
            pct = n * 100 // lim if lim else 0
            marcas = ["🚫 esgotada" if n >= lim else "⚠️" if pct >= AVISO_PERCENTUAL else ""]
            if cooldowns.get((idx, modelo), 0) > agora:
                marcas.append(f"⏸️ chave em pausa ({int(cooldowns[(idx, modelo)] - agora)}s)")
            if pausas.get(modelo, 0) > agora:
                marcas.append(f"⏳ modelo em pausa por timeout ({int(pausas[modelo] - agora)}s)")
            linhas.append(f"• `{modelo}`: {n}/{lim} ({pct}%) " + " ".join(m for m in marcas if m))
    linhas.append(f"Total hoje: {total} chamada(s)")
    texto = "\n".join(l.rstrip() for l in linhas)
    return texto if len(texto) <= 1900 else texto[:1900].rsplit("\n", 1)[0] + "\n…"