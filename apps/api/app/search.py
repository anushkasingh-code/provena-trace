import httpx

from app.config import settings


async def search_web(query: str, max_results: int = 8) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
            json={"query": query, "max_results": max_results, "search_depth": "basic"},
        )
        response.raise_for_status()
        return response.json()["results"]
