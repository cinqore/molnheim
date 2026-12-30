#!/usr/bin/env bash
# Update a panel of the image OLD, with users, hosts and VMs in it, to the image NEW: bash dev/test-update.sh OLD NEW
set -euo pipefail
old=$1 new=$2 panel=molnheim-update-test
clean() { docker rm -fv "$panel" >/dev/null 2>&1 || true; }
trap clean EXIT
docker run -d --name "$panel" "$old" >/dev/null
for _ in $(seq 60); do
    docker exec "$panel" healthcheck >/dev/null 2>&1 && break
    sleep 5
done
docker exec "$panel" healthcheck
echo "From $(docker exec "$panel" cat VERSION) to $(docker run --rm --entrypoint cat "$new" VERSION)"
docker exec -i -u www-data "$panel" venv/bin/python3 manage.py shell <<'PY'
from django.contrib.auth.models import User; from computes.models import Compute; from instances.models import Instance
for number in "123":  # the rehearsal lets one more or less pass, as a running panel's users go on working
    User.objects.create_superuser(f"update-{number}", password="only-for-this-test")
    host = Compute.objects.create(name=f"kvm-{number}", hostname=f"192.0.2.{number}", login="panel", bmc_password="only-for-this-test", type=1)
    Instance.objects.create(compute=host, name=f"vm-{number}", uuid=f"11111111-2222-4333-8444-55555555555{number}")

PY
MOLNHEIM_CONTAINER=$panel sh rehearse-update.sh "$new"
