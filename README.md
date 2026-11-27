# TrackFlow API — Rastreamento de Entregas em Alta Escala

API desenvolvida com **Python, FastAPI, MongoDB, Redis e Docker** para gerenciamento e rastreamento de entregas com alto volume de eventos e consultas de baixa latência.

---

## Como Baixar e Testar o Projeto

### Pré-requisitos
* **Git** instalado.
* **Docker** e **Docker Compose** instalados e em execução (no Windows/Mac, certifique-se de que o **Docker Desktop** esteja aberto).

### 1. Clonar o repositório e acessar a pasta
```bash
git clone [https://github.com/019382/TrackFlow-API.git](https://github.com/019382/TrackFlow-API.git)
cd TrackFlow-API
```

### 2. Subir a aplicação completa com Docker
```bash
docker compose up --build -d
```
Esse único comando constrói a imagem da API em Python e sobe automaticamente os três contêineres conectados: **FastAPI** (porta `8000`), **MongoDB** (porta `27017`) e **Redis** (porta `6379`), já criando o banco de dados e todos os índices.

### 3. Dados Mínimos para Validação Manual (Swagger UI)
Abra o navegador e acesse **`http://localhost:8000/docs`**. Utilize os payloads abaixo para validar os fluxos principais:

1. **Cadastrar uma entrega (`POST /deliveries`):**
```json
{
  "tracking_code": "BR20260001",
  "customer": {
    "id": "cli_101",
    "name": "João Silva",
    "email": "joao@email.com"
  },
  "destination": {
    "city": "Palmas",
    "state": "TO",
    "address": "Quadra 104 Sul"
  },
  "carrier": "Loggi Express"
}
```

2. **Registrar eventos de rastreamento (`POST /deliveries/{tracking_code}/events`):**
   * Informe `tracking_code = BR20260001` e envie os eventos abaixo:
```json
{
  "status": "EM_TRANSITO",
  "location": "Centro de Distribuição - Goiânia/GO",
  "description": "Objeto em transferência entre unidades"
}
```
```json
{
  "status": "SAIU_ENTREGA",
  "location": "Base Operacional - Palmas/TO",
  "description": "Objeto saiu para entrega ao destinatário"
}
```

3. **Validar as consultas:**
   * **`GET /deliveries/BR20260001/quick-status`**: Retorna o status mais recente diretamente do Redis (`"source": "redis_cache"`).
   * **`GET /deliveries/BR20260001`**: Retorna os dados completos da entrega já atualizados.
   * **`GET /deliveries/BR20260001/events`**: Lista o histórico ordenado do evento mais recente para o mais antigo.
   * **`GET /deliveries/status/SAIU_ENTREGA`**: Filtra entregas pela situação atual.
   * **`GET /customers/cli_101/deliveries`**: Lista todas as entregas vinculadas ao cliente.
   * **`GET /deliveries`**: Lista as entregas atualizadas recentemente.

### 4. Testar em Alto Volume (Dataset de Carga Concorrente)
Para popular automaticamente **500 entregas** e **5.000 eventos simultâneos** (com 2.000 eventos concentrados em `BR202600001`) e medir a latência do Redis e do MongoDB:
```bash
pip install httpx
python stress_test.py
```

### 5. Encerrar e limpar o ambiente após os testes
Para parar os contêineres e limpar os volumes de dados de teste:
```bash
docker compose down -v
```

---

## Arquitetura e Decisões de Persistência

### 1. Modelagem no MongoDB

#### Collection: `deliveries`
* **Responsabilidade:** Armazenar os dados cadastrais da entrega e um resumo desnormalizado de seu estado mais recente.
* **Estrutura dos Documentos:**
```json
{
  "_id": "ObjectId('...')",
  "tracking_code": "BR20260001",
  "customer": {
    "id": "cli_101",
    "name": "João Silva",
    "email": "joao@email.com"
  },
  "destination": {
    "city": "Palmas",
    "state": "TO",
    "address": "Quadra 104 Sul"
  },
  "carrier": "Loggi Express",
  "current_status": "EM_TRANSITO",
  "last_location": "Centro de Distribuição - Goiânia/GO",
  "last_event_description": "Objeto em transferência",
  "updated_at": "2026-11-26T22:00:00Z",
  "created_at": "2026-11-25T14:30:00Z"
}
```
* **Embedding vs. Referências:**
  * **Embedding:** Dados do cliente (`customer`), destino (`destination`) e o resumo do último status (`current_status`, `last_location`, `updated_at`) são incorporados diretamente no documento.
  * **Referência externa:** O histórico completo de eventos **não** é incorporado aqui.
* **Principais Consultas:**
  * Buscar entrega pelo código de rastreio (`tracking_code`).
  * Listar entregas filtradas por situação (`current_status`) ordenadas por atualização recente.
  * Listar entregas de um cliente específico (`customer.id`) ordenadas por atualização recente.
  * Recuperar entregas atualizadas recentemente (`updated_at`).
* **Índices Utilizados:**
  * `{ "tracking_code": 1 }` *(unique)*
  * `{ "customer.id": 1, "updated_at": -1 }`
  * `{ "current_status": 1, "updated_at": -1 }`
  * `{ "updated_at": -1 }`
* **Justificativa da Modelagem:** Como dados de cliente e destino são estáticos durante o transporte, incorporá-los elimina a necessidade de `$lookup` (JOINs) nas leituras. Manter os campos do último estado atualizados no documento principal evita consultar a collection de eventos apenas para saber a situação atual da entrega. Os índices compostos garantem filtros e ordenação direta via *Index Scan*.

---

#### Collection: `tracking_events`
* **Responsabilidade:** Armazenar o histórico cronológico completo e imutável de eventos de rastreamento de todas as entregas (crescimento ilimitado).
* **Estrutura dos Documentos:**
```json
{
  "_id": "ObjectId('...')",
  "event_id": "evt_9981",
  "tracking_code": "BR20260001",
  "status": "EM_TRANSITO",
  "location": "Centro de Distribuição - Goiânia/GO",
  "description": "Objeto em transferência",
  "occurred_at": "2026-11-26T22:00:00Z"
}
```
* **Embedding vs. Referências:** Utiliza **referência lógica** (`tracking_code`) vinculando cada evento à entrega correspondente em `deliveries`.
* **Principais Consultas:** Recuperar os últimos $N$ eventos de uma entrega (`tracking_code`), ordenados do mais recente para o mais antigo (com suporte a paginação por cursor `before` ou `skip`/`limit`).
* **Índices Utilizados:**
  * `{ "tracking_code": 1, "occurred_at": -1 }`
  * `{ "event_id": 1 }` *(unique, sparse)*
* **Justificativa da Modelagem:** Uma única entrega pode acumular milhares de eventos. Armazená-los em um array dentro de `deliveries` causaria crescimento ilimitado do documento, realocações frequentes em disco e risco de violar o limite de 16 MB por documento BSON. Separar em `tracking_events` com índice composto permite recuperar apenas os últimos registros sem carregar o histórico inteiro em memória.

---

### 2. Modelagem no Redis

| Finalidade | Formato da Chave | Estrutura Utilizada | TTL | Justificativa |
| :--- | :--- | :--- | :--- | :--- |
| Acesso de baixa latência à situação atual de cada entrega | `delivery:status:{tracking_code}` | **String** (JSON serializado com `tracking_code`, `current_status`, `last_location`, `updated_at`) | `3600` segundos (1 hora) | O endpoint `/quick-status` recebe altíssimo volume de leitura. O padrão *Cache-Aside* evita consultas repetitivas ao disco do MongoDB, entregando respostas em memória RAM (< 5 ms). O TTL de 1 hora remove automaticamente entregas antigas ou finalizadas, otimizando o uso de memória. |

---

### 3. Estratégias de Escalabilidade e Consistência Adotadas
* **Proteção contra eventos fora de ordem (Concorrência):** A atualização do estado atual em `deliveries` usa filtro condicional atômico (`updated_at <= occurred_at`), garantindo que eventos atrasados na rede sejam registrados no histórico (`tracking_events`), mas não sobrescrevam um status mais recente.
* **Paginação por Cursor (`?before=ISO_TIMESTAMP`):** Evita a degradação de performance causada por `skip` alto em entregas com milhares de eventos.
* **Pool de Conexões e Serialização Rápida:** Uso de `Motor` (assíncrono) com `maxPoolSize=100`, pool no Redis (`max_connections=100`) e `orjson` para serialização JSON de alta vazão.
