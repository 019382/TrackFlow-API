import asyncio
import httpx
import random
import time
from datetime import datetime, timezone, timedelta

BASE_URL = "http://localhost:8000"

async def run_stress_test():
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30.0) as client:
        print("1. Criando 500 entregas...")
        t0 = time.perf_counter()
        tasks = []
        for i in range(500):
            payload = {
                "tracking_code": f"BR2026{i:05d}",
                "customer": {"id": f"cli_{i % 50}", "name": f"Cliente {i % 50}"},
                "destination": {"city": "Palmas", "state": "TO"},
                "carrier": random.choice(["Loggi", "Correios", "Jadlog"]),
            }
            tasks.append(client.post("/deliveries", json=payload))
        await asyncio.gather(*tasks)
        print(f"   Concluído em {time.perf_counter() - t0:.2f}s")

        print("2. Disparando 5.000 eventos (2.000 concentrados em BR202600001)...")
        t0 = time.perf_counter()
        sem = asyncio.Semaphore(50)

        async def send_event(code, idx):
            async with sem:
                dt = datetime.now(timezone.utc) + timedelta(seconds=idx)
                await client.post(
                    f"/deliveries/{code}/events",
                    json={
                        "status": random.choice(["POSTADO", "EM_TRANSITO", "SAIU_ENTREGA", "ENTREGUE"]),
                        "location": f"Unidade Logística {idx % 20}",
                        "description": f"Movimentação #{idx}",
                        "occurred_at": dt.isoformat(),
                    },
                )

        event_tasks = [send_event("BR202600001", i) for i in range(2000)]
        event_tasks += [send_event(f"BR2026{random.randint(0, 499):05d}", i) for i in range(3000)]
        await asyncio.gather(*event_tasks)
        print(f"   Concluído em {time.perf_counter() - t0:.2f}s")

        print("3. Medindo latência (Redis vs MongoDB Indexado)...")
        t0 = time.perf_counter()
        r1 = await client.get("/deliveries/BR202600001/quick-status")
        t_redis = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        r2 = await client.get("/deliveries/BR202600001/events?limit=10")
        t_mongo = (time.perf_counter() - t0) * 1000

        print(f"   Quick-status ({r1.json()['source']}): {t_redis:.2f} ms")
        print(f"   Últimos 10 de 2.000 eventos (MongoDB): {t_mongo:.2f} ms")

if __name__ == "__main__":
    asyncio.run(run_stress_test())