FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get install -y --no-install-recommends \
    acl ca-certificates gnupg mariadb-client mariadb-server nodejs python3-venv tzdata \
    php-cli php-bcmath php-curl php-gd php-intl php-mbstring php-mysql php-sqlite3 php-xml php-zip \
    && useradd --create-home tester
WORKDIR /opt/test
COPY requirements-s3.txt .
RUN python3 -m venv /opt/test && bin/pip download --only-binary=:all: --require-hashes -r requirements-s3.txt -d wheels \
    && bin/pip install --no-index --find-links=wheels --require-hashes -r requirements-s3.txt
COPY paymenter.version .
COPY tools/fetch_fixture.py tools/paymenter_pin.py tools/
RUN cd tools && python3 -c 'from fetch_fixture import download; download("../paymenter.tar.gz")'
USER tester
WORKDIR /repo
