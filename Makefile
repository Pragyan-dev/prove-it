.PHONY: env-up env-down fault

override NAME := $(value NAME)
export NAME

env-up env-down fault:
	@bash lab/gate.sh $@
