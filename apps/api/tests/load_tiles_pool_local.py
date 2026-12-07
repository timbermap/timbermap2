"""Prueba de carga LOCAL de los endpoints de tiles (pool de conexiones).
Uso: 1) levantar la API real con módulos faltantes simulados:
      DB_HOST=127.0.0.1 DB_PORT=55432 ... python3 tests/load_tiles_pool_local.py serve apps/api 8772
   2) en otra terminal: python3 tests/load_tiles_pool_local.py load 8772 <job_id con points_tiles>
Nunca contra prod."""
import sys, os
import asyncio, httpx, time
from collections import Counter
if sys.argv[1] == "serve":
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    from unittest import mock
    sys.path.insert(0, sys.argv[1])
    import google.cloud
    for n in ('svix', 'svix.webhooks', 'resend'):
        sys.modules[n] = mock.MagicMock()
    sys.modules['google.cloud.tasks_v2'] = mock.MagicMock(); google.cloud.tasks_v2 = sys.modules['google.cloud.tasks_v2']
    import main, uvicorn
    uvicorn.run(main.app, host='127.0.0.1', port=int(sys.argv[2]), log_level='warning')
else:
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    from collections import Counter
    B = f'http://127.0.0.1:{sys.argv[1]}'; JOB = sys.argv[2]; OUT = 'bbbbbbbb-0000-4000-8000-000000000001'
    tiles = [(16, x, y) for x in range(22278, 22284) for y in range(39004, 39010)] + [(17, x, y) for x in range(44558, 44566) for y in range(78012, 78016)]
    async def main():
        async with httpx.AsyncClient(timeout=90, limits=httpx.Limits(max_connections=200)) as c:
            reqs = [c.get(f'{B}/job-outputs/{OUT}/tiles/{z}/{x}/{y}?clerk_id=cliente') for z, x, y in tiles]
            reqs += [c.get(f'{B}/annotation/jobs/{JOB}/points/{z}/{x}/{y}?clerk_id=admin') for z, x, y in tiles[:40]]
            t = time.time(); rs = await asyncio.gather(*reqs, return_exceptions=True)
            codes = Counter(getattr(r, 'status_code', type(r).__name__) for r in rs)
            vo = Counter(getattr(r, 'status_code', 'exc') for r in rs[:len(tiles)])
            print(f'  {len(reqs)} tiles en paralelo ({len(tiles)} de View on map + 40 de anotación) en {time.time()-t:.2f}s → {dict(codes)} | View on map: {dict(vo)}')
    asyncio.run(main())
