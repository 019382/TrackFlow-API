import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx

BASE_URL = os.getenv("API_URL", "http://localhost:8000")


async def seed_and_validate():
    base_time = datetime.now(timezone.utc) - timedelta(hours=6)

    sample_deliveries = [
        {
            "tracking_code": "TF20260001",
            "customer": {"id": "cli_001", "name": "Maria Silva", "email": "maria@exemplo.com"},
            "destination": {"city": "Palmas", "state": "TO", "address": "Quadra 104 Sul, 120"},
            "carrier": "Loggi Express",
            "created_at": (base_time).isoformat(),
        },
        {
            "tracking_code": "TF20260002",
            "customer": {"id": "cli_001", "name": "Maria Silva", "email": "maria@exemplo.com"},
            "destination": {"city": "Araguaína", "state": "TO", "address": "Av. Cônego João Lima, 450"},
            "carrier": "Jadlog",
            "created_at": (base_time + timedelta(minutes=15)).isoformat(),
        },
        {
            "tracking_code": "TF20260003",
            "customer": {"id": "cli_002", "name": "João Pereira", "email": "joao@exemplo.com"},
            "destination": {"city": "Goiânia", "state": "GO", "address": "Setor Bueno, Rua T-38"},
            "carrier": "Correios SEDEX",
            "created_at": (base_time + timedelta(minutes=30)).isoformat(),
        },
        {
            "tracking_code": "TF20260004",
            "customer": {"id": "cli_003", "name": "Ana Costa", "email": "ana@exemplo.com"},
            "destination": {"city": "Brasília", "state": "DF", "address": "SQN 208, Bloco B"},
            "carrier": "Loggi Express",
            "created_at": (base_time + timedelta(minutes=45)).isoformat(),
        },
    ]

    sample_events = [
        ("TF20260001", {
            "event_id": "seed-evt-001",
            "status": "POSTADO",
            "location": "Agência São Paulo - SP",
            "description": "Objeto postado pelo remetente",
            "occurred_at": (base_time + timedelta(hours=1)).isoformat(),
        }),
        ("TF20260001", {
            "event_id": "seed-evt-002",
            "status": "EM_TRANSITO",
            "location": "Hub Goiânia - GO",
            "description": "Em transferência para Palmas - TO",
            "occurred_at": (base_time + timedelta(hours=3)).isoformat(),
        }),
        ("TF20260001", {
            "event_id": "seed-evt-003",
            "status": "SAIU_PARA_ENTREGA",
            "location": "CDD Palmas - TO",
            "description": "Objeto saiu para entrega ao destinatário",
            "occurred_at": (base_time + timedelta(hours=5)).isoformat(),
        }),
        ("TF20260002", {
            "event_id": "seed-evt-004",
            "status": "EM_TRANSITO",
            "location": "Hub Brasília - DF",
            "description": "Em trânsito para o destino",
            "occurred_at": (base_time + timedelta(hours=2)).isoformat(),
        }),
        ("TF20260003", {
            "event_id": "seed-evt-005",
            "status": "ENTREGUE",
            "location": "Goiânia - GO",
            "description": "Entregue ao destinatário",
            "occurred_at": (base_time + timedelta(hours=4)).isoformat(),
        }),
    ]

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15.0) as client:
        print(f"Conectando à API em {BASE_URL}...")

        # 0. Healthcheck
        health = await client.get("/health")
        assert health.status_code == 200, f"Healthcheck falhou: {health.text}"
        print(f"[OK] GET /health -> {health.json()}")

        # 1. Cadastrar entregas
        for payload in sample_deliveries:
            resp = await client.post("/deliveries", json=payload)
            assert resp.status_code in (201, 409), f"Erro ao criar {payload['tracking_code']}: {resp.text}"
            tag = "criada" if resp.status_code == 201 else "já existia"
            print(f"[OK] POST /deliveries ({payload['tracking_code']}) -> {tag}")

        # 2. Registrar eventos
        for code, event in sample_events:
            resp = await client.post(f"/deliveries/{code}/events", json=event)
            assert resp.status_code in (201, 409), f"Erro no evento {event['event_id']}: {resp.text}"
            tag = "registrado" if resp.status_code == 201 else "já existia (idempotência)"
            print(f"[OK] POST /deliveries/{code}/events ({event['status']}) -> {tag}")

        # 2b. Testar evento histórico fora de ordem (não deve sobrescrever SAIU_PARA_ENTREGA)
        late_event = {
            "event_id": "seed-evt-late-001",
            "status": "EM_TRANSITO",
            "location": "Triagem Anápolis - GO",
            "description": "Registro atrasado de passagem intermediária",
            "occurred_at": (base_time + timedelta(hours=2)).isoformat(),
        }
        late_resp = await client.post("/deliveries/TF20260001/events", json=late_event)
        assert late_resp.status_code in (201, 409), f"Erro no evento fora de ordem: {late_resp.text}"
        if late_resp.status_code == 201:
            assert late_resp.json()["updated_current_state"] is False
        print("[OK] Proteção contra evento fora de ordem validada")

        # 2c. Testar idempotência de event_id duplicado
        dup_resp = await client.post("/deliveries/TF20260001/events", json=sample_events[0][1])
        assert dup_resp.status_code == 409, f"Esperado 409 para event_id duplicado, recebeu {dup_resp.status_code}"
        print("[OK] Idempotência via event_id duplicado validada (HTTP 409)")

        # 3. Consultar uma entrega
        d_resp = await client.get("/deliveries/TF20260001")
        assert d_resp.status_code == 200
        d_data = d_resp.json()
        assert d_data["current_status"] == "SAIU_PARA_ENTREGA", f"Status inesperado: {d_data['current_status']}"
        print(f"[OK] GET /deliveries/TF20260001 -> status={d_data['current_status']}, events_count={d_data['events_count']}")

        # 4. Recuperar últimos eventos + Cursor Pagination determinística
        p1 = await client.get("/deliveries/TF20260001/events?limit=2")
        assert p1.status_code == 200
        p1_data = p1.json()
        assert p1_data["count"] == 2
        p2 = await client.get(
            "/deliveries/TF20260001/events",
            params={
                "limit": 2,
                "before": p1_data["next_cursor"],
                "before_id": p1_data["next_cursor_id"],
            },
        )
        assert p2.status_code == 200
        assert p2.json()["count"] >= 1
        print(f"[OK] GET /deliveries/TF20260001/events -> página 1 ({p1_data['count']}), página 2 ({p2.json()['count']})")

        # 4b. Verificar 404 para entrega inexistente
        not_found = await client.get("/deliveries/NAO_EXISTE/events")
        assert not_found.status_code == 404
        print("[OK] GET /deliveries/NAO_EXISTE/events -> HTTP 404")

        # 5. Listar entregas por situação (case-insensitive)
        by_status = await client.get("/deliveries/status/em_transito")
        assert by_status.status_code == 200
        assert len(by_status.json()) >= 1
        print(f"[OK] GET /deliveries/status/em_transito -> {len(by_status.json())} entrega(s)")

        # 6. Consultar entregas de um cliente
        by_customer = await client.get("/customers/cli_001/deliveries")
        assert by_customer.status_code == 200
        assert len(by_customer.json()) >= 2
        print(f"[OK] GET /customers/cli_001/deliveries -> {len(by_customer.json())} entrega(s)")

        # 7. Recuperar entregas atualizadas recentemente
        recent = await client.get("/deliveries?limit=10")
        assert recent.status_code == 200
        assert len(recent.json()) >= 4
        print(f"[OK] GET /deliveries -> {len(recent.json())} entrega(s) recentes")

        # 8. Informar rapidamente a situação atual (Redis Cache)
        quick = await client.get("/deliveries/TF20260001/quick-status")
        assert quick.status_code == 200
        q_data = quick.json()
        assert q_data["current_status"] == "SAIU_PARA_ENTREGA"
        print(f"[OK] GET /deliveries/TF20260001/quick-status -> source={q_data['source']}, status={q_data['current_status']}")

        print("\nTodos os dados de exemplo foram inseridos e todos os 8 requisitos da API foram validados com sucesso!")


if __name__ == "__main__":
    asyncio.run(seed_and_validate())
