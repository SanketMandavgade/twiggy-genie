# Twiggy Genie 🍔

AI-powered food ordering assistant built for the Hurix AI Builder Challenge 2026.

## Overview
Twiggy Genie enables users to interact with a food ordering system using natural language through an MCP-powered backend.

## Features
- Restaurant discovery and menu browsing
- Cart management
- Order preview and placement
- Order tracking and cancellation
- User authentication
- Budget-aware ordering and confirmation safeguards

## MCP Integration
Implemented a Streamable HTTP MCP server exposing 8 commerce tools:
- `search_restaurants`
- `get_menu`
- `add_to_cart`
- `view_cart`
- `preview_order`
- `place_order`
- `track_order`
- `cancel_order`

## Tech Stack
- Python
- FastAPI
- PostgreSQL
- MCP (Streamable HTTP)
- SQLAlchemy

## Deployment
Backend API: https://twiggy-genie-api-1ohh.onrender.com

MCP Endpoint: https://twiggy-genie-api-1ohh.onrender.com/mcp

## Repository
This repository contains the backend and MCP server implementation for Twiggy Genie.
