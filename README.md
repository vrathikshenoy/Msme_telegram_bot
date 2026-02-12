# Tender Intelligence Bot for MSMEs

An AI-powered Telegram bot that automatically monitors the Indian Government e-Marketplace (GeM) BidPlus portal for government tenders and sends personalized alerts to MSME (Micro, Small and Medium Enterprises) bidders.

## Features

- **Automated Tender Monitoring**: Scrapes GeM BidPlus portal every 2 hours for new opportunities
- **AI-Powered Analysis**: Uses Google Gemini to analyze tender eligibility, requirements, and risks
- **Smart Matching**: Matches tenders against user business profiles using keyword filtering + AI matching
- **PDF Processing**: Downloads and analyzes tender documents automatically
- **Telegram Notifications**: Sends personalized alerts with tender summaries and eligibility status
- **Corrigendum Detection**: Tracks document changes and notifies affected users
- **On-Demand Search**: Users can search tenders anytime with `/find` command

## How It Works

1. **Scheduled Scanning**: Bot automatically scans GeM portal every 2 hours (daily full scan at 1:00 AM)
2. **Tender Extraction**: Playwright-based scraper navigates listings and parses bid cards
3. **AI Analysis**: Google Gemini analyzes PDFs for eligibility, EMD, deadlines, MSME benefits, and risks
4. **User Matching**: Matches tenders against registered user profiles (business type, sectors, keywords)
5. **Notifications**: Sends targeted Telegram alerts to eligible users

## Quick Start

### Prerequisites

- Python 3.12+
- Telegram Bot Token (from [@BotFather](https://t.me/BotFather))
- Google Gemini API Key (optional but recommended)

### Installation

1. Clone the repository:
```bash
git clone https://github.com/vrathikshenoy/Msme_telegram_bot.git
cd Msme_telegram_bot
```

2. Install dependencies using uv (recommended) or pip:
```bash
# Using uv (fast)
uv sync

# Or using pip
pip install -r requirements.txt
```

3. Install Playwright browsers:
```bash
playwright install chromium
```

4. Create `.env` file:
```bash
TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here
GOOGLE_API_KEY=your_google_gemini_api_key_here
ADMIN_CHAT_ID=your_admin_chat_id_here
```

5. Run the bot:
```bash
python main.py
```

### Docker Deployment

```bash
docker build -t tender-bot .
docker run -d --env-file .env tender-bot
```

## Telegram Commands

| Command | Description |
|---------|-------------|
| `/start` | Start the bot and see welcome message |
| `/setup` | Create or update your business profile |
| `/find <keyword>` | Search tenders by keyword |
| `/details <bid_number>` | Get full AI analysis of a specific tender |
| `/sync` | (Admin only) Trigger immediate full scan |

## Project Structure

```
├── bot.py              # Main Telegram bot - commands & scheduled jobs
├── pipeline.py         # End-to-end pipeline orchestrator
├── gem_scraper.py      # GeM portal scraper (Playwright)
├── ai_engine.py        # Google Gemini AI analysis
├── pdf_processor.py    # PDF text extraction
├── database.py         # Async SQLite database layer
├── storage.py          # File storage with versioning
├── rate_limiter.py     # Gemini API rate limiting
├── config.py           # Centralized configuration
├── schemas.py          # Pydantic data models
├── main.py             # Entry point
├── pyproject.toml      # Dependencies
└── Dockerfile          # Container configuration
```

## Configuration

Key settings in `config.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `GEMINI_MODEL` | gemini-2.5-flash | AI model for analysis |
| `GEMINI_RPM` | 14 | Rate limit (requests/minute) |
| `PIPELINE_INTERVAL` | 7200 | Seconds between scans (2 hours) |
| `SCRAPER_DEFAULT_PAGES` | 5 | Pages to scrape per run |

## Tech Stack

- **Python 3.12+** - Core language
- **Playwright** - Browser automation for scraping
- **Google Gemini** - AI document analysis
- **python-telegram-bot** - Telegram Bot API
- **aiosqlite** - Async SQLite database
- **pdfplumber** - PDF text extraction
- **Pydantic** - Data validation
- **Docker** - Containerization

## Data Flow

```
GeM Portal → Scraper → Database → PDF Download → AI Analysis → 
User Matching → Telegram Notification
```

## Development

Run tests:
```bash
pytest
```

Run specific test file:
```bash
pytest tests/test_ai_engine.py
```

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `TELEGRAM_BOT_TOKEN` | Yes | Telegram Bot API token |
| `GOOGLE_API_KEY` | No | Google Gemini API key (recommended) |
| `ADMIN_CHAT_ID` | No | Admin Telegram chat ID for `/sync` |

## License

MIT License

## Disclaimer

This is a **decision-support system only**. It provides information about tenders but:
- Never submits bids automatically
- Does not provide legal advice
- Requires human verification of all tender details
- Stops on captcha (human-in-the-loop design)

## Support

For issues and feature requests, please use the GitHub issue tracker.
