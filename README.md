# Twiggy Genie 🍔
### AI-Powered Food Ordering Assistant | India AI Open – AI Engineer Build

## Overview

Twiggy Genie is an AI-powered food ordering backend that enables users to interact with restaurant and ordering services through natural-language-driven agent workflows.

It integrates a FastAPI backend with a Streamable HTTP MCP server, exposing commerce operations as tools that an AI agent can use to discover restaurants, browse menus, manage carts, and handle orders.

## Key Features

- Restaurant discovery and menu browsing
- Add items to cart and view cart
- Order preview and placement
- Order tracking and cancellation
- Bearer-token-based authentication
- Budget-aware ordering safeguards
- Order validation and confirmation flow
- PostgreSQL-backed data persistence
- MCP tool integration through Streamable HTTP

## MCP Tools

The MCP server exposes the following eight commerce tools:

| Tool | Description |
|---|---|
| `search_restaurants` | Search available restaurants |
| `get_menu` | Retrieve restaurant menus |
| `add_to_cart` | Add items to the cart |
| `view_cart` | View current cart |
| `preview_order` | Preview order details |
| `place_order` | Place an order |
| `track_order` | Track order status |
| `cancel_order` | Cancel an order |

**MCP Endpoint:**

`https://twiggy-genie-api-1ohh.onrender.com/mcp`

## Architecture

```text
AI Assistant / MCP Client
          |
          v
Streamable HTTP MCP Server
          |
          v
     FastAPI Backend
          |
          v
 Authentication & Validation
          |
          v
 Commerce Services
          |
          v
     PostgreSQL
```

## Tech Stack

- **Language:** Python
- **Backend:** FastAPI
- **Database:** PostgreSQL
- **ORM:** SQLAlchemy
- **Migrations:** Alembic
- **AI Integration:** Model Context Protocol (MCP)
- **Transport:** Streamable HTTP
- **Testing:** Pytest
- **Deployment:** Render

## Live Deployment

- **Backend API:** https://twiggy-genie-api-1ohh.onrender.com
- **Health Check:** https://twiggy-genie-api-1ohh.onrender.com/health
- **API Documentation:** https://twiggy-genie-api-1ohh.onrender.com/docs
- **MCP Endpoint:** https://twiggy-genie-api-1ohh.onrender.com/mcp

## Project Structure

```text
twiggy-genie/
│
├── twiggy-genie-module5/
│   └── backend/
│       ├── app/
│       ├── alembic/
│       ├── scripts/
│       ├── tests/
│       └── requirements.txt
│
├── conftest.py
├── server.py
├── test_ordering_and_safeguards.py
└── README.md
```

## Local Setup

### 1. Clone the repository

```bash
git clone https://github.com/SanketMandavgade/twiggy-genie.git
cd twiggy-genie
```

### 2. Navigate to backend

```bash
cd twiggy-genie-module5/backend
```

### 3. Create virtual environment

```bash
python -m venv venv
```

Activate it:

**Windows**
```bash
venv\Scripts\activate
```

**Linux / macOS**
```bash
source venv/bin/activate
```

### 4. Install dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure environment

Create a `.env` file using `.env.example` as a reference.

Configure the required database connection and authentication settings. Never commit credentials or production secrets.

### 6. Run database migrations and seed data

```bash
alembic upgrade head
python -m scripts.seed
```

### 7. Start the API server

```bash
uvicorn app.main:app --reload
```

The API will be available at:

`http://localhost:8000`

## Running Tests

```bash
pytest
```

## Security & Ordering Safeguards

The backend implements authentication and validation checks around commerce operations. Ordering workflows include budget-related safeguards and confirmation checks intended to prevent unintended order placement.

## Project Scope

This repository contains the backend and MCP server implementation of Twiggy Genie. The live deployment provides the backend API and MCP endpoint.

## Author

**Sanket Mandavgade**

GitHub: [@SanketMandavgade](https://github.com/SanketMandavgade)

Built for the India AI Open – AI Engineer Build Challenge.
