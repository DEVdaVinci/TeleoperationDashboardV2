# Relay · Teleoperation Dashboard V2

Single local operator station for the simulated SO-101. Docker Desktop must be running Linux containers. The only public-facing processes on the host bind to the loopback interface. Use one Daphne process per station.

```powershell
docker compose up --build -d
docker compose ps
curl.exe http://127.0.0.1:5173/api/health/
docker compose down
```

PostgreSQL 17 and media use named volumes. Start again with `docker compose up -d`. The development server proxies REST and WebSockets. Run a production frontend check with `npm ci --prefix frontend` and `npm run build --prefix frontend`.
