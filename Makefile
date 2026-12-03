.PHONY: drill kind-drill kind-down check

drill:        ## three-node PostgreSQL failover drill, no Kubernetes needed
	python3 drill/pg_failover_drill.py

kind-drill:   ## the same drill on a local three-zone Kubernetes cluster
	./drill/kind_drill.sh

kind-down:
	./drill/kind_drill.sh down

check:        ## formatting and validation, as CI runs them
	terraform fmt -check -recursive terraform
	cd terraform/envs/example && terraform init -backend=false -input=false && terraform validate
