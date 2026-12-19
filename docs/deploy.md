# Deploying Provena on Render

The API runs as a Docker web service on Render and stores jobs and events in Neon Postgres. The Blueprint does not create a Render Postgres database; Neon is configured separately.

## Before deploying

1. Push the repository to a Git provider supported by Render.
2. Create a Neon project and database. In the Neon dashboard, copy the **pooled** connection string for the database. Use the pooled URL for the production API; Neon identifies pooled endpoints with `-pooler` in the hostname. Keep the URL private.
3. Create a Tavily API key and keep it private.

See [Neon's connection pooling guide](https://neon.com/docs/connect/connection-pooling) for details about pooled endpoints.

## Deploy

1. In the Render Dashboard, choose **New > Blueprint** and connect this repository.
2. Review `render.yaml`. It defines one Docker web service, builds from `apps/api/Dockerfile` with `apps/api` as its context, and checks `/health`.
3. When prompted for the variables marked `sync: false`, set `DATABASE_URL` to the Neon pooled connection string and `TAVILY_API_KEY` to the Tavily key. The Blueprint contains no secret values.
4. Deploy. The container runs `python -m app.migrate` before starting Uvicorn. Check the service logs for migration and startup errors.
5. Open the service URL. `/` serves the claim form and live event stream; `/health` is the health check.

Render supplies `PORT` at runtime. The container listens on that port, defaulting to `10000` for local runs. No local `.env` file is needed by the deployed service. To rotate a secret, update it in the Render Dashboard and redeploy.

## Free-tier sleep behavior

Render spins a free web service down after 15 minutes without inbound traffic. It starts again on the next HTTP request, which can take about a minute; the first visitor after idle may see a loading delay. An open event stream can be interrupted by a spin-down or restart, so the browser's `EventSource` reconnect behavior may be needed to resume watching. For continuously available service, use a paid web-service plan. See [Render's free instance limits](https://render.com/docs/free#spinning-down-on-idle).
