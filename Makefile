.PHONY: test tf-fmt tf-validate docker-push run-processor run-hitl

test:
	python3 -m unittest discover -s tests -p "test_*.py" -v

tf-fmt:
	terraform -chdir=infra/terraform fmt -recursive -check

tf-validate:
	terraform -chdir=infra/terraform init -backend=false
	terraform -chdir=infra/terraform validate

docker-push:
	bash scripts/build_and_push.sh $(PROJECT_ID) $(or $(REGION),us-central1) $(or $(REPO),ap-pipeline) $(or $(TAG),latest)

run-processor:
	AP_BACKEND_MODE=memory uvicorn services.processor.app.main:app --reload --port 8080

run-hitl:
	AP_BACKEND_MODE=memory uvicorn services.hitl_ui.app.main:app --reload --port 8081
