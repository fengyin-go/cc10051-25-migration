.PHONY: install backend frontend test scenario

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test:
	cd backend && .venv/bin/python -m unittest discover -s tests -v

scenario:
	cd backend && .venv/bin/python scripts/scenario.py
