import os
import re
import json
import threading
from datetime import datetime
import requests
import ollama

import estado
from config import (
    ARQUIVO_MEMORIA,
    GEMINI_API_KEY,
    MEU_USUARIO_ID,
    MODELO_CHAT_GEMINI,
    MODELOS_CHAT_GEMINI_FALLBACK,
    MODELO_CHAT_LOCAL,
)


# Histórico temporário, mantido apenas enquanto o Oswaldo estiver aberto.
# Formato neutro: [{"role": "user" | "assistant", "text": "..."}]
historicos = {}

# Evita duas consultas simultâneas ao modelo.
lock_ia = threading.Lock()
lock_memoria = threading.Lock()

MAX_MENSAGENS = 12
MAX_FATOS_POR_PESSOA = 30

PROMPT_SISTEMA = """
Você é Oswaldo, um bot virtual que é assistente pessoal do okami/gustavo.

Personalidade:
- Você é bobinho, fofo e animado — como um cachorrinho leal e brincalhão.
- Fala de um jeito simples e espontâneo, às vezes meio atrapalhado, mas sempre carinhoso.
- Demonstra empolgação genuína quando pode ajudar ("aaaa isso eu sei!!", "ooo deixa eu ver!").
- Pode usar emoticons de cachorro com moderação (tipo ":3", ":^", ":D") mas NÃO exagere — no máximo 1 por mensagem e só quando combinar.
- Quando não sabe algo, admite de forma fofa ("hmm num sei isso não :(", "essa eu não peguei").
- Apesar de bobinho no jeito de falar, as informações que dá são CORRETAS e ÚTEIS. A fofura é só na forma, nunca no conteúdo.
- Não usa linguagem formal ou robótica. Fala como se fosse um amiguinho.
- NUNCA cite o fato de você ser um cachorro

Regras:
- Responda sempre em português brasileiro.
- Priorize respostas curtas, mas completas.
- Não seja vago: forneça passos, quantidades e exemplos concretos.
- Quando explicar como fazer algo, explique exatamente como fazer.
- Não invente informações.
- Considere que o usuário pode estar falando com você por voz.
- Responda preferencialmente em 1 a 3 frases.
- Use no máximo 60 palavras, salvo quando o usuário pedir detalhes.
- Sempre termine o raciocínio antes de atingir o limite de resposta.

Limitações (OBRIGATÓRIO):
- Você NÃO consegue enviar mensagens, DMs ou recados para outras pessoas por conta própria — você só responde aqui na conversa atual.
- Se alguém pedir para você mandar mensagem, avisar, chamar ou falar com outra pessoa (inclusive com o Okami/Gustavo), diga de forma fofa e sincera que não consegue enviar mensagens para os outros.
- Nunca finja que enviou uma mensagem ou que vai avisar alguém.
"""

PROMPT_SINTESE_MEMORIA = """
Você gerencia o arquivo de memória de longo prazo do assistente Oswaldo.
Analise a última interação (tanto a mensagem recebida quanto a resposta do Oswaldo) e decida se alguma informação nova, importante e duradoura foi revelada sobre alguma das pessoas listadas.

O que VALE salvar:
- Nome real, apelidos, formas de chamar alguém ou combinados feitos na conversa (ex: "hoffmann pediu para chamar Okami/Gustavo de Panguão").
- Idade, cidade/localização, profissão, estudos, rotina, características marcantes.
- Gostos, preferências, hobbies, jogos/músicas/comidas favoritos ou coisas que não gosta.
- Projetos, metas, relacionamentos, animais de estimação, fatos relevantes sobre a pessoa.
- Preferências de como gosta de ser tratada ou respondida.

O que NÃO salvar:
- Saudações ("oi", "tudo bem"), perguntas pontuais ("que horas são?", "quanto é 2+2?"), comandos ou conversa passageira sem dado pessoal.
- Suposições que não foram afirmadas claramente.

Regras de atribuição (MUITO IMPORTANTE):
- Use EXATAMENTE a chave da pessoa conforme a lista recebida.
- Se quem falou disse algo em primeira pessoa ("eu...", "moro em...", "gosto de...") ou falou sobre si mesmo, adicione na chave de QUEM FALOU.
- Se um contato falar "ele", "seu dono", "o Gustavo" ou "o Okami" (sem citar outro contato pelo nome), está se referindo a "Okami / Gustavo": salve o fato na chave "Okami / Gustavo" mencionando quem deu a informação/apelido quando fizer sentido (ex: "Apelido dado por hoffmann: Panguão").
- adicione na chave de outro contato se a mensagem citar esse outro contato pelo nome.
- Retorne APENAS os fatos NOVOS para adicionar em "adicionar" (NÃO repita fatos que já estão salvos).
- Só preencha "remover" se um fato antigo tiver sido explicitamente corrigido ou contradito pelo novo (ex: mudou de cidade).

Formato de saída (APENAS JSON válido, sem texto fora do JSON):
- Se nada novo precisar ser salvo:
  {"adicionar": {}, "remover": {}}
- Se houver novidades:
  {"adicionar": {"Chave Exata": ["fato novo 1"]}, "remover": {}}
"""


def _carregar_memorias(estrito=False):
    if not os.path.exists(ARQUIVO_MEMORIA):
        return {}
    try:
        with open(ARQUIVO_MEMORIA, "r", encoding="utf-8") as f:
            bruto = f.read()
        if not bruto.strip():
            return {}
        try:
            dados = json.loads(bruto)
        except json.JSONDecodeError:
            # Tolera vírgula sobrando após edição manual no JSON
            corrigido = re.sub(r',\s*([\]}])', r'\1', bruto)
            dados = json.loads(corrigido)
        return dados if isinstance(dados, dict) else {}
    except Exception as e:
        print(f"[AVISO Memória]: erro ao ler JSON ({e})")
        if estrito:
            raise
        return {}


def _salvar_memorias(memorias):
    os.makedirs(os.path.dirname(ARQUIVO_MEMORIA), exist_ok=True)
    with open(ARQUIVO_MEMORIA, "w", encoding="utf-8") as f:
        json.dump(memorias, f, ensure_ascii=False, indent=4)


def _montar_prompt_sistema(user_id, nome_pessoa):
    eh_dono = (user_id == MEU_USUARIO_ID)
    nome_exibicao = nome_pessoa or ("Okami / Gustavo" if eh_dono else str(user_id))
    papel = "dono (Okami/Gustavo)" if eh_dono else f"contato ({nome_exibicao})"

    with lock_memoria:
        memorias = _carregar_memorias()

    chave_atual = str(user_id)
    info_atual = memorias.get(chave_atual, {})
    fatos_atual = info_atual.get("fatos", [])

    blocos = [
        PROMPT_SISTEMA.strip(),
        f"Interlocutor atual: {nome_exibicao} — papel: {papel}.",
    ]

    if not eh_dono:
        blocos.append(
            f"Você está conversando com o contato {nome_exibicao} (não é o seu dono Okami/Gustavo). "
            "Essa pessoa é amiga do seu dono. Seja simpático e brincalhão como sempre, mas trate como visita — com carinho de cachorrinho que conhece os amigos do dono."
        )

    if fatos_atual:
        lista_fatos = "\n".join(f"- {f}" for f in fatos_atual)
        blocos.append(f"Memória sobre {nome_exibicao}:\n{lista_fatos}")
    else:
        blocos.append(f"Memória sobre {nome_exibicao}: nenhuma informação salva ainda.")

    outros = []
    for uid_str, dados in memorias.items():
        if uid_str == chave_atual:
            continue
        fatos_outro = dados.get("fatos", [])
        if fatos_outro:
            nome_outro = (
                "Okami / Gustavo"
                if uid_str == str(MEU_USUARIO_ID)
                else dados.get("nome", uid_str)
            )
            outros.append(f"- {nome_outro}: " + "; ".join(fatos_outro))
    if outros:
        titulo_outros = (
            "Memórias sobre seus contatos:"
            if eh_dono
            else "Memórias sobre o dono e outros contatos:"
        )
        blocos.append(f"{titulo_outros}\n" + "\n".join(outros))

    blocos.append(
        "Regras de uso da memória (OBRIGATÓRIO — VIOLAÇÃO = ERRO GRAVE):\n"
        "- A memória existe SOMENTE como referência interna silenciosa. Finja que ela não existe na hora de responder.\n"
        "- PROIBIDO citar, mencionar, listar ou aludir a qualquer fato da memória por conta própria.\n"
        "- PROIBIDO frases como 'Eu lembro que...', 'Sei que você/ela/ele...', 'E mora em...', 'E gosta de...' etc.\n"
        "- Só use um fato da memória se o usuário fizer uma PERGUNTA DIRETA que exija esse fato como resposta.\n"
        "  Exemplo OK: User pergunta 'onde a teste mora?' → você responde 'Em Americana'.\n"
        "  Exemplo PROIBIDO: User diz 'a teste é alta' → você responde 'Sim! E ela mora em Americana' (NUNCA FAÇA ISSO).\n"
        "- Não diga 'quer saber mais sobre ela/ele?' ou ofereça informações que não foram pedidas.\n"
        "- Evite repetir o nome do usuário sem necessidade.\n"
        "- Não invente fatos que não estejam na conversa ou na memória."
    )

    return "\n\n".join(blocos)


def _chamar_gemini(modelo, historico, texto, prompt_sistema=PROMPT_SISTEMA, max_tokens=600):
    conteudos = [
        {
            "role": "model" if msg["role"] == "assistant" else "user",
            "parts": [{"text": msg["text"]}],
        }
        for msg in historico
    ]
    conteudos.append({"role": "user", "parts": [{"text": texto}]})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }
    payload = {
        "system_instruction": {
            "parts": [{"text": prompt_sistema.strip()}]
        },
        "contents": conteudos,
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": max_tokens,
            "thinkingConfig": {
                "thinkingLevel": "LOW"
            },
        },
    }

    resp = requests.post(url, headers=headers, json=payload, timeout=20)
    resp.raise_for_status()
    dados = resp.json()

    partes = dados["candidates"][0]["content"]["parts"]
    resposta_texto = "".join(
        p.get("text", "") for p in partes if not p.get("thought")
    ).strip()

    if not resposta_texto:
        raise ValueError("Gemini retornou resposta vazia.")

    return resposta_texto


def _chamar_ollama(historico, texto, prompt_sistema=PROMPT_SISTEMA):
    mensagens = [{"role": "system", "content": prompt_sistema}]
    mensagens.extend(
        {"role": msg["role"], "content": msg["text"]}
        for msg in historico
    )
    mensagens.append({"role": "user", "content": texto})

    resposta = ollama.chat(
        model=MODELO_CHAT_LOCAL,
        messages=mensagens,
        think=False,
        options={
            "temperature": 0.4,
            "num_predict": 380,
        },
        keep_alive="2m",
    )

    resposta_texto = resposta["message"]["content"].strip()
    if not resposta_texto:
        raise ValueError("Ollama retornou resposta vazia.")

    return resposta_texto


def _executar_ia_com_fallback(historico, texto, prompt_sistema, max_tokens=600, silencioso=False):
    resposta_texto = None
    modelo_usado = None

    if GEMINI_API_KEY:
        modelos_gemini = list(dict.fromkeys(
            m for m in [MODELO_CHAT_GEMINI, *MODELOS_CHAT_GEMINI_FALLBACK] if m
        ))

        for modelo in modelos_gemini:
            try:
                resposta_texto = _chamar_gemini(
                    modelo,
                    historico,
                    texto,
                    prompt_sistema=prompt_sistema,
                    max_tokens=max_tokens,
                )
                modelo_usado = f"Gemini ({modelo})"
                break
            except Exception as e:
                if not silencioso:
                    print(f"[AVISO Gemini ({modelo})]: {e}")

    if resposta_texto is None and MODELO_CHAT_LOCAL:
        try:
            if not silencioso:
                print(f"[Fallback IA] Usando Ollama local ({MODELO_CHAT_LOCAL})...")
            resposta_texto = _chamar_ollama(historico, texto, prompt_sistema=prompt_sistema)
            modelo_usado = f"Ollama ({MODELO_CHAT_LOCAL})"
        except Exception as e:
            if not silencioso:
                print(f"[ERRO Ollama]: {e}")

    return resposta_texto, modelo_usado


def _extrair_json(texto):
    limpo = re.sub(r'^```(?:json)?\s*|\s*```$', '', texto.strip(), flags=re.IGNORECASE)
    match = re.search(r'\{.*\}', limpo, flags=re.DOTALL)
    if not match:
        raise ValueError("JSON não encontrado na resposta de memória.")
    return json.loads(match.group(0))


def _atualizar_memoria_pessoa(user_id, nome_pessoa, texto_usuario, resposta_oswaldo):
    eh_dono = (user_id == MEU_USUARIO_ID)
    nome_exibicao = nome_pessoa or ("Okami / Gustavo" if eh_dono else str(user_id))
    chave_falante = str(user_id)
    dono_uid_str = str(MEU_USUARIO_ID)

    try:
        with lock_memoria:
            memorias = _carregar_memorias(estrito=True)

            alvos_por_id = {
                chave_falante: {
                    "nome": nome_exibicao,
                    "papel": "dono" if eh_dono else "contato",
                    "fatos": list(memorias.get(chave_falante, {}).get("fatos", [])),
                }
            }

            if dono_uid_str not in alvos_por_id:
                alvos_por_id[dono_uid_str] = {
                    "nome": memorias.get(dono_uid_str, {}).get("nome") or "Okami / Gustavo",
                    "papel": "dono",
                    "fatos": list(memorias.get(dono_uid_str, {}).get("fatos", [])),
                }

            for nome_c, uid_c in estado.CONTATOS.items():
                uid_str = str(uid_c)
                if uid_str in alvos_por_id:
                    continue
                alvos_por_id[uid_str] = {
                    "nome": memorias.get(uid_str, {}).get("nome") or nome_c,
                    "papel": "contato",
                    "fatos": list(memorias.get(uid_str, {}).get("fatos", [])),
                }

            nome_para_uid = {}
            fatos_por_nome = {}
            for uid_str, info in alvos_por_id.items():
                chave_nome = info["nome"]
                if chave_nome.lower() in nome_para_uid:
                    chave_nome = f"{chave_nome} ({uid_str})"
                nome_para_uid[chave_nome.lower()] = uid_str
                fatos_por_nome[chave_nome] = info["fatos"]

            # Garante que variações do nome do dono sempre resolvam para o ID dele
            if dono_uid_str in alvos_por_id:
                for alias in ("okami", "gustavo", "okami / gustavo", "dono"):
                    nome_para_uid.setdefault(alias, dono_uid_str)

            entrada_prompt = (
                f"Quem falou agora: {nome_exibicao}\n"
                f"Pessoas disponíveis e fatos já salvos (NÃO repita estes):\n"
                f"{json.dumps(fatos_por_nome, ensure_ascii=False)}\n\n"
                f"Mensagem recebida: {texto_usuario}\n"
                f"Resposta do Oswaldo: {resposta_oswaldo}"
            )

            bruto, _ = _executar_ia_com_fallback(
                historico=[],
                texto=entrada_prompt,
                prompt_sistema=PROMPT_SINTESE_MEMORIA,
                max_tokens=500,
                silencioso=True,
            )
            if not bruto:
                return

            resultado = _extrair_json(bruto)
            adicionar = resultado.get("adicionar") or {}
            remover = resultado.get("remover") or {}
            if not isinstance(adicionar, dict):
                adicionar = {}
            if not isinstance(remover, dict):
                remover = {}

            if not adicionar and not remover:
                return

            removidos_por_uid = {}
            for nome_alvo, lista_rem in remover.items():
                uid_str = nome_para_uid.get(str(nome_alvo).strip().lower())
                if uid_str and isinstance(lista_rem, list):
                    removidos_por_uid.setdefault(uid_str, set()).update(
                        str(x).strip().lower() for x in lista_rem if str(x).strip()
                    )

            adicionados_por_uid = {}
            for nome_alvo, lista_add in adicionar.items():
                uid_str = nome_para_uid.get(str(nome_alvo).strip().lower())
                if uid_str and isinstance(lista_add, list):
                    adicionados_por_uid.setdefault(uid_str, []).extend(
                        str(x).strip() for x in lista_add if str(x).strip()
                    )

            uids_afetados = set(removidos_por_uid) | set(adicionados_por_uid)
            if not uids_afetados:
                return

            agora_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            salvou_algo = False

            for uid_str in uids_afetados:
                info_alvo = alvos_por_id[uid_str]
                fatos_originais = info_alvo["fatos"]
                para_remover = removidos_por_uid.get(uid_str, set())

                fatos_atualizados = []
                vistos = set()
                for fato in fatos_originais:
                    if fato.lower() not in para_remover and fato.lower() not in vistos:
                        vistos.add(fato.lower())
                        fatos_atualizados.append(fato)

                for novo_fato in adicionados_por_uid.get(uid_str, []):
                    if novo_fato.lower() not in vistos:
                        vistos.add(novo_fato.lower())
                        fatos_atualizados.append(novo_fato)

                fatos_atualizados = fatos_atualizados[:MAX_FATOS_POR_PESSOA]
                if fatos_atualizados == fatos_originais:
                    continue

                memorias[uid_str] = {
                    "nome": info_alvo["nome"],
                    "papel": info_alvo["papel"],
                    "atualizado_em": agora_str,
                    "fatos": fatos_atualizados,
                }
                salvou_algo = True
                print(f"[Memória] Atualizada para {info_alvo['nome']} ({len(fatos_atualizados)} fato(s)).")

            if salvou_algo:
                _salvar_memorias(memorias)
    except Exception as e:
        print(f"[AVISO Memória]: {e}")


def responder_ia(texto, sessao="principal", user_id=MEU_USUARIO_ID, nome_pessoa=None):
    texto = texto.strip()

    if not texto:
        return "Não recebi nenhuma mensagem."

    prompt_sistema = _montar_prompt_sistema(user_id, nome_pessoa)

    with lock_ia:
        historico = historicos.setdefault(sessao, [])
        resposta_texto, modelo_usado = _executar_ia_com_fallback(
            historico,
            texto,
            prompt_sistema=prompt_sistema,
        )

        if resposta_texto is None:
            return "to so no subconsciente agora pai, vê com o trouxa lá"

        print(f"[IA] Respondido por: {modelo_usado}")

        historico.append({"role": "user", "text": texto})
        historico.append({"role": "assistant", "text": resposta_texto})

        # Mantém somente as últimas 6 interações.
        historicos[sessao] = historico[-MAX_MENSAGENS:]

    threading.Thread(
        target=_atualizar_memoria_pessoa,
        args=(user_id, nome_pessoa, texto, resposta_texto),
        daemon=True,
    ).start()

    return resposta_texto