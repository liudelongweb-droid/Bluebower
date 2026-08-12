# Project Plan - Real Estate AI Agent

## Objective
Design a robust, automated system to scrape real estate listings, analyze them using AI, and notify users of high-value opportunities.

## Proposed Tech Stack
- **Scraping**: `playwright` (handles dynamic content)
- **Scheduling**: `APScheduler` or Azure Functions (Timer Trigger)
- **AI Analysis**: `langchain` + `openai` (or Azure OpenAI)
- **Database**: Azure SQL Database (Relational) or Azure Cosmos DB (NoSQL)
- **Notifications**: `SendGrid` or SMTP
- **Environment**: Python 3.10+

## System Architecture (Proposed)

```mermaid
graph TD
    Scheduler[APScheduler/Azure Timer] --> Scraper[Playwright Scraper]
    Scraper --> RawData[Raw Listing Data]
    RawData --> DB[(Azure Database)]
    RawData --> AI[AI Analysis Engine - LangChain]
    AI --> Scoring[Scoring & Insights]
    Scoring --> DB
    Scoring --> Filter{Score > Threshold?}
    Filter -- Yes --> Notifier[Email Notifier - SendGrid]
    Filter -- No --> End[End]
```

## Next Steps
1. Finalize `design.md` with detailed component descriptions.
2. Update `requirements.txt` with initial library versions.
3. Review plan with the user.
