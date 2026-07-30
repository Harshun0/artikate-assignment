# Makefile — Artikate Assessment
# All commands assume Docker is running and you've copied .env.example → .env

.PHONY: help setup up down migrate seed test test-all shell logs

# Default target
help:
	@echo ""
	@echo "  make setup    — full one-command setup (install, migrate, seed, start)"
	@echo "  make up       — start all services (web, celery, redis, db, flower)"
	@echo "  make down     — stop all services"
	@echo "  make migrate  — run Django migrations"
	@echo "  make seed     — seed the database with orders test data"
	@echo "  make test     — run the test suite (no Redis/Postgres required)"
	@echo "  make test-all — run all tests including integration (requires Redis+Postgres)"
	@echo "  make shell    — open Django shell inside the web container"
	@echo "  make logs     — tail logs for all services"
	@echo ""

# One-command setup: copy .env, build images, start services, migrate, seed.
# Satisfies the "5 minute setup" requirement.
setup:
	@echo "==> Copying .env.example to .env (safe if .env already exists)"
	@cp -n .env.example .env 2>/dev/null || echo "    .env already exists, skipping"
	@echo "==> Building Docker images..."
	docker-compose build
	@echo "==> Starting services (Postgres + Redis first)..."
	docker-compose up -d db redis
	@echo "==> Waiting for Postgres to be healthy..."
	@until docker-compose exec -T db pg_isready -U artikate -d artikate_dev; do sleep 1; done
	@echo "==> Running migrations..."
	docker-compose run --rm web python manage.py migrate
	@echo "==> Creating Django superuser (admin/admin for dev)..."
	docker-compose run --rm web python manage.py shell -c \
		"from django.contrib.auth import get_user_model; U=get_user_model(); \
		 U.objects.filter(username='admin').exists() or \
		 U.objects.create_superuser('admin','admin@example.com','admin')"
	@echo "==> Seeding database..."
	docker-compose run --rm web python manage.py seed_orders
	@echo "==> Starting all services..."
	docker-compose up -d
	@echo ""
	@echo "  Setup complete. Services running:"
	@echo "    Django:  http://localhost:8000"
	@echo "    Admin:   http://localhost:8000/admin  (admin/admin)"
	@echo "    Silk:    http://localhost:8000/silk"
	@echo "    Flower:  http://localhost:5555"
	@echo ""

up:
	docker-compose up

down:
	docker-compose down

migrate:
	docker-compose run --rm web python manage.py migrate

seed:
	docker-compose run --rm web python manage.py seed_orders

# Run tests inside Docker (full environment with Postgres + Redis)
test:
	docker-compose run --rm \
		-e DJANGO_SETTINGS_MODULE=artikate_assessment.settings \
		web pytest -v --tb=short -m "not integration"

test-all:
	docker-compose run --rm \
		-e DJANGO_SETTINGS_MODULE=artikate_assessment.settings \
		web pytest -v --tb=short -m ""

shell:
	docker-compose exec web python manage.py shell

logs:
	docker-compose logs -f
