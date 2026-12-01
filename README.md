# TrackFlow API — Rastreamento de Entregas

API desenvolvida com **FastAPI**, **MongoDB** e **Redis**, totalmente conteinerizada com **Docker / Docker Compose**, projetada para o **Case 01 — TrackFlow: Rastreamento de Entregas**, suportando alto volume de eventos por entrega e consultas de baixa latência ao estado mais recente.

---

## Sumário

- [Arquitetura Geral](#arquitetura-geral)
- [Como Executar o Projeto](#como-executar-o-projeto)
- [Validação Rápida e Dados Mínimos](#validação-rápida-e-dados-mínimos)
- [Endpoints da API e Exemplos](#endpoints-da-api-e-exemplos)
- [Modelagem das Collections (MongoDB)](#modelagem-das-collections-mongodb)
- [Documentação dos Índices](#documentação-dos-índices)
- [Uso do Redis](#uso-do-redis)
- [Justificativa das Decisões de Modelagem](#justificativa-das-decisões-de-modelagem)

---

## Arquitetura Geral

```mermaid
flowchart LR
    Client["Cliente / Integrador"] --> API["FastAPI (4 workers + ORJSON)"]
    API -- "Write-Through condicional (Lua) / Cache-Aside (HGETALL)" --> Redis[("Redis 7.2\n(Hash + TTL + allkeys-lru)")]
    API -- "Persistência + Consultas Indexadas (Motor Async)" --> Mongo[("MongoDB 7.0\ndeliveries + tracking_events")]
```

### Estrutura do Repositório

```text
trackflow-api/
├── app/
│   ├── __init__.py
│   ├── database.py      # Conexões MongoDB/Redis, índices e Lua script atômico
│   ├── main.py          # Endpoints FastAPI, lifespan, fallback e paginação
│   └── schemas.py       # Modelos Pydantic v2 (entrada, saída e normalização UTC)
├── docker-compose.yml   # Orquestração da API, MongoDB e Redis com healthchecks
├── Dockerfile           # Imagem Python 3.11 + Uvicorn
├── requirements.txt     # Dependências fixadas
├── seed.py              # Script de carga mínima e validação dos 8 requisitos
├── stress_test.py       # Benchmark de carga (500 entregas + 5.000 eventos)
└── README.md
```

---

## Como Executar o Projeto

### Pré-requisitos

- **Docker** e **Docker Compose** instalados (não é necessário instalar Python, MongoDB ou Redis na máquina local).

### Passo a passo

1. Clone o repositório e acesse a pasta:
   ```bash
   git clone https://github.com/019382/TrackFlow-API.git
   cd TrackFlow-API
   ```

2. Suba todos os serviços (API, MongoDB e Redis):
   ```bash
   docker compose up --build -d
   ```
   > O `docker-compose.yml` utiliza `healthcheck` no MongoDB e no Redis (`condition: service_healthy`), garantindo que a API só inicie e crie os índices após os bancos estarem prontos para conexões.

3. Verifique se os serviços estão saudáveis:
   ```bash
   curl http://localhost:8000/health
   ```
   Resposta esperada:
   ```json
   {"status":"ok","mongodb":"up","redis":"up"}
   ```

4. Acesse a documentação interativa (Swagger UI):
   - **Swagger UI:** http://localhost:8000/docs
   - **ReDoc:** http://localhost:8000/redoc

5. Para encerrar o ambiente (e opcionalmente limpar os volumes):
   ```bash
   docker compose down        # preserva os dados no volume mongo_data
   docker compose down -v     # remove também os volumes persistidos
   ```

---

## Validação Rápida e Dados Mínimos

Os scripts de validação rodam **diretamente dentro do container da API**, sem exigir nenhuma dependência instalada no computador do avaliador.

### 1. Popular dados mínimos e validar os 8 requisitos funcionais

```bash
docker compose exec api python seed.py
```

O script `seed.py` é idempotente e valida automaticamente:
- Cadastro de entregas (`POST /deliveries`) para múltiplos clientes e transportadoras;
- Registro de eventos sequenciais, **evento histórico fora de ordem** (confirmando que não sobrescreve o estado atual) e **evento duplicado** via `event_id` (confirmando retorno `HTTP 409`);
- Consulta completa de entrega (`GET /deliveries/{tracking_code}`);
- Últimos eventos com **paginação por cursor determinística** (`before` + `before_id`) e retorno `HTTP 404` para entrega inexistente;
- Listagem por situação (case-insensitive), por cliente, atualizadas recentemente e consulta rápida via Redis (`GET /deliveries/{tracking_code}/quick-status`).

### 2. Teste de carga e latência (milhares de eventos)

```bash
docker compose exec api python stress_test.py
```

Cria **500 entregas** e dispara **5.000 eventos** concorrentes (sendo **2.000 concentrados em uma única entrega**), medindo em seguida a latência do `quick-status` (Redis) e da busca dos 10 últimos eventos em meio a ~2.001 registros (MongoDB indexado).

---

## Endpoints da API e Exemplos

| # | Requisito da Atividade | Método e Rota |
| :-: | :--- | :--- |
| 0 | Healthcheck (MongoDB + Redis) | `GET /health` |
| 1 | Cadastrar uma entrega | `POST /deliveries` |
| 2 | Registrar novos eventos de rastreamento | `POST /deliveries/{tracking_code}/events` |
| 3 | Consultar uma entrega | `GET /deliveries/{tracking_code}` |
| 4 | Recuperar os últimos eventos de uma entrega | `GET /deliveries/{tracking_code}/events` |
| 5 | Listar entregas por situação | `GET /deliveries/status/{status}` |
| 6 | Consultar entregas de determinado cliente | `GET /customers/{customer_id}/deliveries` |
| 7 | Recuperar entregas atualizadas recentemente | `GET /deliveries` |
| 8 | Informar rapidamente a situação atual | `GET /deliveries/{tracking_code}/quick-status` |

### Exemplos com `curl`

#### 1. Cadastrar uma entrega
```bash
curl -X POST http://localhost:8000/deliveries \
  -H "Content-Type: application/json" \
  -d '{
    "tracking_code": "BR20260001",
    "customer": {
      "id": "cli_001",
      "name": "Maria Silva",
      "email": "maria@exemplo.com"
    },
    "destination": {
      "city": "Palmas",
      "state": "TO",
      "address": "Quadra 104 Sul, 120"
    },
    "carrier": "Loggi Express"
  }'
```

#### 2. Registrar um novo evento de rastreamento
```bash
curl -X POST http://localhost:8000/deliveries/BR20260001/events \
  -H "Content-Type: application/json" \
  -d '{
    "event_id": "evt-001",
    "status": "EM_TRANSITO",
    "location": "CD Goiânia - GO",
    "description": "Objeto em transferência para Palmas - TO"
  }'
```

#### 3. Consultar uma entrega
```bash
curl http://localhost:8000/deliveries/BR20260001
```

#### 4. Recuperar os últimos eventos de uma entrega (com cursor opcional)
```bash
curl "http://localhost:8000/deliveries/BR20260001/events?limit=10"

# Próxima página usando os cursores retornados (next_cursor e next_cursor_id):
curl "http://localhost:8000/deliveries/BR20260001/events?limit=10&before=2026-12-01T15:00:00Z&before_id=674c8f..."
```

#### 5. Listar entregas por situação
```bash
curl "http://localhost:8000/deliveries/status/EM_TRANSITO?limit=20&skip=0"
```

#### 6. Consultar entregas de um cliente
```bash
curl "http://localhost:8000/customers/cli_001/deliveries?limit=20&skip=0"
```

#### 7. Recuperar entregas atualizadas recentemente
```bash
curl "http://localhost:8000/deliveries?limit=20"

# Com filtro temporal opcional (entregas atualizadas a partir de uma data ISO-8601):
curl "http://localhost:8000/deliveries?limit=20&since=2026-12-01T00:00:00Z"
```

#### 8. Informar rapidamente a situação atual (baixa latência via Redis)
```bash
curl http://localhost:8000/deliveries/BR20260001/quick-status
```
Exemplo de resposta:
```json
{
  "tracking_code": "BR20260001",
  "current_status": "EM_TRANSITO",
  "last_location": "CD Goiânia - GO",
  "last_event_description": "Objeto em transferência para Palmas - TO",
  "updated_at": "2026-12-01T17:10:00Z",
  "source": "redis_cache"
}
```

---

## Modelagem das Collections (MongoDB)

Banco de dados: **`trackflow`**

### 1. Collection `deliveries`

Armazena os dados cadastrais da entrega e um **resumo desnormalizado do estado atual** (atualizado atomicamente a cada evento mais recente).

```json
{
  "_id": "ObjectId('...')",
  "tracking_code": "BR20260001",
  "customer": {
    "id": "cli_001",
    "name": "Maria Silva",
    "email": "maria@exemplo.com"
  },
  "destination": {
    "city": "Palmas",
    "state": "TO",
    "address": "Quadra 104 Sul, 120"
  },
  "carrier": "Loggi Express",
  "current_status": "EM_TRANSITO",
  "last_location": "CD Goiânia - GO",
  "last_event_description": "Objeto em transferência para Palmas - TO",
  "events_count": 2,
  "created_at": "ISODate('2026-12-01T14:00:00.000Z')",
  "updated_at": "ISODate('2026-12-01T17:10:00.000Z')"
}
```

### 2. Collection `tracking_events`

Armazena o **histórico imutável (append-only)** de todos os eventos de rastreamento, vinculados à entrega por `tracking_code`.

```json
{
  "_id": "ObjectId('...')",
  "tracking_code": "BR20260001",
  "event_id": "evt-001",
  "status": "EM_TRANSITO",
  "location": "CD Goiânia - GO",
  "description": "Objeto em transferência para Palmas - TO",
  "occurred_at": "ISODate('2026-12-01T17:10:00.000Z')"
}
```

---

## Documentação dos Índices

Todos os índices são criados automaticamente no startup da aplicação (`create_indexes` em `app/database.py`), seguindo a **regra ESR (Equality → Sort → Range)** do MongoDB para evitar `COLLSCAN` e `SORT` em memória:

| Collection | Nome do Índice | Campos | Opções | Consultas Atendidas |
| :--- | :--- | :--- | :--- | :--- |
| `deliveries` | `idx_deliveries_tracking_code_unique` | `{ tracking_code: 1 }` | `unique: true` | `GET /deliveries/{tracking_code}`, `quick-status` (fallback), validação de existência e unicidade no cadastro. |
| `deliveries` | `idx_deliveries_customer_updated` | `{ "customer.id": 1, updated_at: -1 }` | — | `GET /customers/{customer_id}/deliveries` (igualdade em `customer.id` + ordenação decrescente por `updated_at`). |
| `deliveries` | `idx_deliveries_status_updated` | `{ current_status: 1, updated_at: -1 }` | — | `GET /deliveries/status/{status}` e `GET /deliveries?status=...&since=...` (igualdade em `current_status` + ordenação/range em `updated_at`). |
| `deliveries` | `idx_deliveries_updated_desc` | `{ updated_at: -1 }` | — | `GET /deliveries` (entregas atualizadas recentemente, com ou sem filtro `since`). |
| `tracking_events` | `idx_events_tracking_occurred_id` | `{ tracking_code: 1, occurred_at: -1, _id: -1 }` | — | `GET /deliveries/{tracking_code}/events` (igualdade em `tracking_code` + ordenação decrescente e paginação por cursor determinística sem empates de milissegundo). |
| `tracking_events` | `idx_events_event_id_unique` | `{ event_id: 1 }` | `unique: true`, `partialFilterExpression: { event_id: { $type: "string" } }` | Garante idempotência contra eventos duplicados quando `event_id` é informado, sem penalizar ou bloquear eventos que omitam esse campo. |

---

## Uso do Redis

O Redis atua como camada de **acesso de baixa latência (sub-milissegundo)** para o estado mais recente de cada entrega (`GET /deliveries/{tracking_code}/quick-status`).

- **Chave:** `delivery:status:{tracking_code}`
- **Estrutura:** **Redis Hash** contendo apenas os campos essenciais:
  - `tracking_code`
  - `current_status`
  - `last_location`
  - `last_event_description`
  - `updated_at` (ISO-8601 UTC)
  - `updated_at_ms` (epoch em milissegundos para comparação numérica atômica)
- **TTL:** `3600` segundos (1 hora, configurável via `CACHE_TTL`), evitando retenção indefinida de entregas antigas já finalizadas.
- **Gestão de memória:** configurado no `docker-compose.yml` com `--maxmemory 256mb --maxmemory-policy allkeys-lru`, garantindo que entregas mais consultadas permaneçam em RAM e as menos acessadas sejam descartadas com segurança caso a memória atinja o limite.
- **Padrão híbrido (Write-Through condicional + Cache-Aside):**
  1. **Escrita (Write-Through com Lua Script):** ao cadastrar uma entrega ou registrar um evento mais recente, um **script Lua atômico** no Redis compara `new_ms >= current_ms` antes de executar `HSET` + `EXPIRE`. Isso elimina *race conditions* sob alta concorrência (um worker atrasado nunca sobrescreve um status mais novo no cache).
  2. **Leitura (Cache-Aside):** `GET /quick-status` lê via `HGETALL`. Em caso de *cache miss*, consulta o MongoDB com **projeção enxuta** (apenas 5 campos, sem `_id`), repopula o Redis e retorna `source: "mongodb_fallback"`.
- **Resiliência (Degradação Graciosa):** todas as chamadas ao Redis possuem timeout curto (`2s`) e tratamento de exceção (`RedisError`). Se o Redis ficar indisponível, as escritas no MongoDB continuam funcionando normalmente e `quick-status` faz fallback automático para o MongoDB (`source: "mongodb_fallback_redis_unavailable"`).

---

## Justificativa das Decisões de Modelagem

### 1. Separação de `tracking_events` vs. Incorporação em `deliveries`
O enunciado destaca que *"uma entrega pode possuir desde poucos eventos até milhares deles"*.
- **Por que NÃO embutir eventos dentro de `deliveries`:** embutir um array de crescimento ilimitado (*Unbounded Array anti-pattern*) causa realocações constantes do documento no WiredTiger, degrada o cache de memória, aumenta drasticamente o tráfego de rede em listagens de entregas e pode atingir o **limite de 16 MB por documento BSON**.
- **Por que separar em `tracking_events`:** garante documentos pequenos e previsíveis, escritas *append-only* rápidas em alto volume e consultas rápidas aos últimos N eventos via índice composto `(tracking_code: 1, occurred_at: -1, _id: -1)`.
- **Trade-off avaliado (Subset Pattern / Bucket Pattern):** manter os últimos ~10 eventos embutidos (*Subset Pattern*) aceleraria leituras da primeira página de eventos, mas adicionaria complexidade de sincronização com eventos fora de ordem. Como o índice composto em `tracking_events` já entrega leitura em poucos milissegundos mesmo com milhares de eventos, a separação limpa oferece melhor equilíbrio entre simplicidade, consistência e escala.

### 2. Desnormalização do Estado Atual em `deliveries`
Os campos `current_status`, `last_location`, `last_event_description`, `events_count` e `updated_at` são mantidos diretamente em `deliveries` (padrão *Computed / Extended Reference*).
- **Motivo:** permite atender as consultas mais frequentes (**entregas por situação**, **entregas de um cliente** e **entregas atualizadas recentemente**) com uma única busca indexada (`IXSCAN`) em `deliveries`, sem necessidade de `$lookup` ou agregações sobre milhões de documentos em `tracking_events`.

### 3. Proteção contra Eventos Fora de Ordem e Concorrência
Em sistemas logísticos distribuídos, eventos de sensores, coletores e transportadoras frequentemente chegam fora de ordem ou duplicados.
- **No MongoDB:** a atualização de `deliveries` usa `find_one_and_update` com filtro `{"tracking_code": code, "updated_at": {"$lte": occurred_at}}`. Se chegar um evento com timestamp anterior ao estado atual, ele é gravado no histórico (`tracking_events`) para auditoria e incrementa `events_count`, mas **não regride** o estado atual nem altera o Redis.
- **No Redis:** o script Lua atômico replica essa mesma invariante (`new_ms >= current_ms`), evitando que requisições concorrentes deixem dados obsoletos no cache.
- **Idempotência:** o índice parcial único em `event_id` bloqueia reprocessamentos duplicados com `HTTP 409`.

### 4. Paginação por Cursor Determinística (`before` + `before_id`)
Em entregas com milhares de eventos, paginação tradicional com `skip` degrada linearmente ($O(\text{skip} + \text{limit})$). O endpoint `GET /deliveries/{tracking_code}/events` oferece **Keyset Pagination** usando `occurred_at` + `_id` como critério de desempate (necessário porque o BSON `Date` possui precisão de milissegundos), mantendo tempo constante via `IXSCAN` único.

### 5. Por que manter apenas o Estado Atual no Redis (e não listas completas)
- **O que entra no Redis:** apenas o snapshot do estado atual (`delivery:status:{tracking_code}`), que tem leitura extremamente frequente, payload pequeno (~200 bytes) e chave direta `O(1)`.
- **O que permanece no MongoDB:** histórico completo (`tracking_events`) e listagens filtradas/paginadas (`por cliente`, `por situação`, `atualizadas recentemente`), que já são atendidas com índices ESR no MongoDB sem o custo de manter múltiplas estruturas secundárias sincronizadas no Redis (como múltiplos `ZSETs` por status/cliente).
