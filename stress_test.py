import asyncio
import os
import random
import time
from datetime import datetime, timedelta, timezone

import httpx

BASE_URL = os.getenv("API_URL", "http://localhost:8000")


async def run_stress_test():
    run_id = int(time.time()) % 100000
    prefix = f"ST{run_id}"
    hot_code = f"{prefix}00001"

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30.0) as client:
        print(f"Executando stress test em {BASE_URL} (prefixo {prefix})...")

        print("1. Criando 500 entregas...")
        t0 = time.perf_counter()
        sem_deliveries = asyncio.Semaphore(50)

        async def create_delivery(i: int):
            async with sem_deliveries:
                payload = {
                    "tracking_code": f"{prefix}{i:05d}",
                    "customer": {"id": f"cli_{i % 50}", "name": f"Cliente {i % 50}"},
                    "destination": {"city": "Palmas", "state": "TO"},
                    "carrier": random.choice(["Loggi", "Correios", "Jadlog"]),
                }
                resp = await client.post("/deliveries", json=payload)
                assert resp.status_code == 201, f"Falha ao criar entrega {i}: {resp.status_code} {resp.text}"

        await asyncio.gather(*(create_delivery(i) for i in range(500)))
        print(f"   Concluído em {time.perf_counter() - t0:.2f}s")

        print(f"2. Disparando 5.000 eventos (2.000 concentrados em {hot_code})...")
        t0 = time.perf_counter()
        sem_events = asyncio.Semaphore(50)
        base_dt = datetime.now(timezone.utc)

        async def send_event(code: str, idx: int):
            async with sem_events:
                dt = base_dt + timedelta(seconds=idx)
                resp = await client.post(
                    f"/deliveries/{code}/events",
                    json={
                        "status": random.choice(["POSTADO", "EM_TRANSITO", "SAIU_PARA_ENTREGA", "ENTREGUE"]),
                        "location": f"Unidade Logística {idx % 20}",
                        "description": f"Movimentação #{idx}",
                        "occurred_at": dt.isoformat(),
                    },
                )
                assert resp.status_code == 201, f"Falha no evento {idx} ({code}): {resp.status_code} {resp.text}"

        event_tasks = [send_event(hot_code, i) for i in range(2000)]
        event_tasks += [send_event(f"{prefix}{random.randint(0, 499):05d}", i) for i in range(3000)]
        await asyncio.gather(*event_tasks)
        print(f"   Concluído em {time.perf_counter() - t0:.2f}s")

        print("3. Medindo latência (Redis vs MongoDB Indexado)...")
        t0 = time.perf_counter()
        r1 = await client.get(f"/deliveries/{hot_code}/quick-status")
        t_redis = (time.perf_counter() - t0) * 1000
        assert r1.status_code == 200, f"Falha em quick-status: {r1.status_code} {r1.text}"

        t0 = time.perf_counter()
        r2 = await client.get(f"/deliveries/{hot_code}/events?limit=10")
        t_mongo = (time.perf_counter() - t0) * 1000
        assert r2.status_code == 200, f"Falha em events: {r2.status_code} {r2.text}"

        print(f"   Quick-status ({r1.json()['source']}): {t_redis:.2f} ms")
        print(f"   Últimos 10 de ~2.001 eventos (MongoDB): {t_mongo:.2f} ms")


if __name__ == "__main__":
    asyncio.run(run_stress_test())
