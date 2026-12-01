# PatchDay — everything you need is a `make` target.  `make help` lists them.
SHELL   := /bin/bash
VERSION ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo dev)
PY      := .venv/bin/python
# macOS's built-in python3 is 3.9; prefer Homebrew's 3.12 for the venv
PYTHON  ?= $(shell command -v python3.12 2>/dev/null || command -v python3)
CLUSTER := patchday
# the example app PatchDay deploys (no trailing comment: make would keep the spaces)
APP     := apps/apex-tracker
LOAD_ENV = set -a; [ -f .env ] && . ./.env; set +a

.PHONY: help
help:  ## show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- local setup
.PHONY: setup env doctor
setup:  ## create .venv and install all Python deps (run once)
	@$(PYTHON) -c "import sys; assert sys.version_info >= (3,12), 'Python 3.12+ needed: brew install python@3.12'"
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements-dev.txt
	@echo "✔ venv ready. Next: make env"

env:  ## create .env with random passwords + API tokens (keeps values you already set)
	@scripts/env-init.sh

doctor:  ## check that every tool and secret is in place
	@scripts/doctor.sh

# ---------------------------------------------------------------- quality
.PHONY: test lint check-migrations
test:  ## run all unit tests (no cluster needed)
	@scripts/test.sh

lint:  ## ruff lint
	$(PY) -m ruff check .

check-migrations:  ## run the migration safety checker on every migration file
	cd platform/migration-checker && ../../$(PY) -m checker --files $(addprefix ../../,$(wildcard db/platform/migrations/*.sql apps/*/db/migrations/*.sql))

# ---------------------------------------------------------------- verify locally before pushing
.PHONY: verify-local verify-e2e
verify-local:  ## everything CI does, on your machine: tests, real-MySQL tests, helm, compose smoke test (~10 min)
	@scripts/verify-local.sh

verify-e2e:  ## full end-to-end on kind: good release succeeds, bad release is rolled back (~25 min)
	@scripts/verify-e2e.sh

# ---------------------------------------------------------------- docker compose (no k8s)
.PHONY: compose-up compose-down
compose-up:  ## run the app + dry-run deployer with docker compose
	docker compose up --build -d
	@echo "profiles http://localhost:8001/docs · leaderboard :8002 · deployer :8080 (token: dev-admin-token)"

compose-down:  ## stop docker compose and delete its data
	docker compose down -v

# ---------------------------------------------------------------- real Apex data
.PHONY: fixtures
fixtures:  ## save REAL Apex API responses for apps/apex-tracker/players.yaml into the mock's fixtures/
	@$(LOAD_ENV); $(APP)/scripts/fixtures.sh

# ---------------------------------------------------------------- kind cluster
.PHONY: up cluster-up secrets monitoring build load migrate deploy-platform register deploy-apps seed down
up: cluster-up secrets monitoring build load migrate deploy-platform register deploy-apps seed  ## EVERYTHING: cluster -> apps running
	@echo ""
	@echo "🎮 PatchDay is up."
	@echo "   deployer   http://localhost:30080/docs"
	@echo "   profiles   http://localhost:30081/players"
	@echo "   leaderboard http://localhost:30082/leaderboards/rp"
	@echo "   grafana    http://localhost:30030  (admin / GRAFANA_ADMIN_PASSWORD in .env)"
	@echo "   next:      make demo NAME=500-on-profile"

cluster-up:  ## create the kind cluster + namespaces + MySQL/Redis
	@kind get clusters 2>/dev/null | grep -qx $(CLUSTER) || kind create cluster --config deploy/kind/kind-config.yaml
	kubectl apply -f deploy/infra/namespaces.yaml

secrets:  ## copy secrets from .env into Kubernetes Secrets
	@$(LOAD_ENV); scripts/secrets.sh

monitoring:  ## install Prometheus + Grafana (kube-prometheus-stack) and dashboards
	@$(LOAD_ENV); scripts/monitoring.sh

build:  ## build all images tagged with the git SHA ($(VERSION))
	scripts/build.sh $(VERSION)

load:  ## load images into kind
	scripts/load.sh $(VERSION)

migrate:  ## run DB migrations + create least-privilege MySQL users
	kubectl apply -f deploy/infra/mysql.yaml -f deploy/infra/redis.yaml
	kubectl -n patchday-infra rollout status statefulset/mysql --timeout=180s
	@$(LOAD_ENV); export MYSQL_HOST=127.0.0.1 MYSQL_PORT=30306; \
	  for i in $$(seq 1 30); do $(PY) -c "import pymysql,os;pymysql.connect(host='127.0.0.1',port=30306,user='root',password=os.environ['MYSQL_ROOT_PASSWORD'])" 2>/dev/null && break; sleep 2; done; \
	  $(PY) tools/migrate.py all && $(PY) tools/migrate.py bootstrap-users

deploy-platform:  ## install/upgrade the deployer
	helm upgrade --install deployer deploy/helm/charts/deployer -n patchday-platform \
	  --set image.tag=$(VERSION) --wait --timeout 3m

register:  ## register every app service (apps/*/services/*/service.yaml) with the platform
	@$(LOAD_ENV); scripts/register.sh

deploy-apps:  ## first install of every app service in staging + prod (later deploys go through the deployer!)
	@$(LOAD_ENV); scripts/deploy-apps.sh $(VERSION)

seed:  ## Apex Tracker: start tracking the players in apps/apex-tracker/players.yaml (prod + staging)
	@[ -f $(APP)/players.yaml ] || cp $(APP)/players.example.yaml $(APP)/players.yaml
	$(PY) $(APP)/tools/seed_players.py --profiles-url http://localhost:30081 --file $(APP)/players.yaml
	@kubectl -n patchday-staging port-forward svc/profiles 18001:80 >/dev/null 2>&1 & PF=$$!; sleep 3; \
	  $(PY) $(APP)/tools/seed_players.py --profiles-url http://localhost:18001 --file $(APP)/players.yaml; kill $$PF

down:  ## delete the kind cluster (all data!)
	kind delete cluster --name $(CLUSTER)

# ---------------------------------------------------------------- demos
.PHONY: deploy demo loadgen mcp-config
deploy:  ## ship current code: make deploy SERVICE=profiles [ENV=prod]
	@$(LOAD_ENV); scripts/ship.sh $(SERVICE) $(or $(ENV),prod) "" $(VERSION)

demo:  ## ship a staged bad release: make demo NAME=500-on-profile [ENV=prod]
	@$(LOAD_ENV); scripts/demo-bad-release.sh $(NAME) $(ENV)

loadgen:  ## generate traffic: make loadgen [SHAPE=steady|patch_day_spike|map_rotation_surge]  (Ctrl+C to stop)
	LOAD_SHAPE=$(or $(SHAPE),steady) $(PY) -m locust -f $(APP)/loadgen/locustfile.py --headless --host http://localhost:30081

mcp-config:  ## print config to connect Claude Code / Claude Desktop to the MCP server
	@$(LOAD_ENV); scripts/mcp-config.sh
