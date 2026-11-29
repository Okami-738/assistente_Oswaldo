import os
import json
import time
from datetime import datetime, timedelta
from config import ARQUIVO_JSON
import estado
from discord_bot import enviar_pv


def formatar_tempo(total_segundos):
    total_segundos = int(round(total_segundos))
    horas, resto = divmod(total_segundos, 3600)
    minutos, segundos = divmod(resto, 60)

    partes = []
    if horas > 0:
        partes.append(f"{horas} {'hora' if horas == 1 else 'horas'}")
    if minutos > 0:
        partes.append(f"{minutos} {'minuto' if minutos == 1 else 'minutos'}")
    if segundos > 0 or not partes:
        partes.append(f"{segundos} {'segundo' if segundos == 1 else 'segundos'}")

    return ", ".join(partes)


def extrair_tempo_e_tarefa(texto_comando):
    from dateparser.search import search_dates

    resultados = search_dates(
        texto_comando, languages=['pt'], settings={'PREFER_DATES_FROM': 'future'}
    )
    if not resultados:
        return 5, texto_comando.capitalize()

    texto_tempo, data_alvo = resultados[0]
    segundos_restantes = (data_alvo - datetime.now()).total_seconds()
    if segundos_restantes <= 0:
        segundos_restantes = 5

    tarefa_limpa = texto_comando.replace(texto_tempo, "").strip()
    for prefixo in ["de ", "para ", "que "]:
        if tarefa_limpa.lower().startswith(prefixo):
            tarefa_limpa = tarefa_limpa[len(prefixo):]

    return segundos_restantes, tarefa_limpa.capitalize()


def carregar_lembretes():
    if not os.path.exists(ARQUIVO_JSON):
        return []
    try:
        with open(ARQUIVO_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def salvar_lembrete_json(tarefa, data_disparo):
    with estado.lock_arquivo:
        lembretes = carregar_lembretes()
        lembretes.append({
            "tarefa": tarefa,
            "disparar_em": data_disparo.strftime("%Y-%m-%d %H:%M:%S")
        })
        with open(ARQUIVO_JSON, "w", encoding="utf-8") as f:
            json.dump(lembretes, f, ensure_ascii=False, indent=4)


def processar_lembrete(conteudo_lembrete):
    segundos, tarefa = extrair_tempo_e_tarefa(conteudo_lembrete)
    data_disparo = datetime.now() + timedelta(seconds=segundos)
    salvar_lembrete_json(tarefa, data_disparo)

    tempo_formatado = formatar_tempo(segundos)
    horario_str = data_disparo.strftime("%H:%M:%S (%d/%m)")
    print(f"    -> [Lembrete] '{tarefa}' salvo para {horario_str}.")

    msg_confirmacao = (
        f"**Lembrete agendado:** {tarefa}\n"
        f"**Horário:** {horario_str} *(em {tempo_formatado})*"
    )
    enviar_pv(msg_confirmacao)


def loop_verificador_json():
    while True:
        time.sleep(2)
        with estado.lock_arquivo:
            lembretes = carregar_lembretes()
            if not lembretes:
                continue

            agora = datetime.now()
            pendentes = []
            alterou = False

            for item in lembretes:
                horario_alvo = datetime.strptime(item["disparar_em"], "%Y-%m-%d %H:%M:%S")
                if agora >= horario_alvo:
                    enviar_pv(f"**Lembrete:** {item['tarefa']}")
                    alterou = True
                else:
                    pendentes.append(item)

            if alterou:
                with open(ARQUIVO_JSON, "w", encoding="utf-8") as f:
                    json.dump(pendentes, f, ensure_ascii=False, indent=4)