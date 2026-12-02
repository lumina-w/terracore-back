"""Lo que las configuraciones de nginx de stg y producción tienen que decir.

No arranca nginx: lee los archivos. Cubre tres cosas que ya se rompieron en uso
real: la CSP bloqueaba la tokenización de la tarjeta (Wompi), el límite de
peticiones cortaba con un 503 sin JSON y el rate limit contaba al nodo de
Cloudflare en vez de al visitante."""

import re
from pathlib import Path

import pytest

NGINX_DIR = Path(__file__).resolve().parent.parent / "nginx"
CONFS = ["nginx.stg.conf", "nginx.prod.conf"]


@pytest.fixture(params=CONFS)
def conf(request):
    return (NGINX_DIR / request.param).read_text()


def test_every_csp_allows_the_wompi_hosts(conf):
    policies = re.findall(r'Content-Security-Policy "([^"]+)"', conf)
    assert policies
    for policy in policies:
        if "connect-src" not in policy:
            continue
        connect_src = re.search(r"connect-src ([^;]+)", policy).group(1).split()
        assert "https://sandbox.wompi.co" in connect_src
        assert "https://production.wompi.co" in connect_src


def test_every_csp_allows_the_weather_hosts(conf):
    # El saludo del Panel pide el clima a Open-Meteo desde el navegador:
    # el geocoder con la dirección de la sede y el pronóstico con sus coordenadas.
    for policy in re.findall(r'Content-Security-Policy "([^"]+)"', conf):
        if "connect-src" not in policy:
            continue
        connect_src = re.search(r"connect-src ([^;]+)", policy).group(1).split()
        assert "https://api.open-meteo.com" in connect_src
        assert "https://geocoding-api.open-meteo.com" in connect_src


def test_rate_limit_answers_429_with_a_json_detail(conf):
    assert re.search(r"limit_req_status\s+429;", conf)
    assert re.search(r"error_page\s+429\s*=\s*@rate_limited;", conf)
    block = re.search(r"location @rate_limited \{(.*?)\n        \}", conf, re.S).group(1)
    assert "application/json" in block
    assert '"detail"' in block
    # Un add_header aquí descartaría las cabeceras de seguridad del server.
    assert "add_header" not in block


def read_conf(name):
    return (NGINX_DIR / name).read_text()


def test_stg_real_ip_is_only_trusted_from_cloudflare():
    conf = read_conf("nginx.stg.conf")
    assert re.search(r"real_ip_header\s+CF-Connecting-IP;", conf)
    trusted = re.findall(r"set_real_ip_from\s+(\S+);", conf)
    assert "173.245.48.0/20" in trusted and "2400:cb00::/32" in trusted
    # Confiar en un rango propio o en todo permitiría falsificar la IP.
    for cidr in trusted:
        assert not cidr.startswith(("127.", "10.", "172.16.", "192.168.", "0.0.0.0"))


def test_prod_real_ip_is_only_trusted_from_the_shared_edge():
    # Prod sits behind the VPS shared edge, which sets X-Real-IP. Only the
    # fixed subnet of the terracore-edge network may set it: trusting any other
    # range would let a client forge its address.
    conf = read_conf("nginx.prod.conf")
    assert re.search(r"real_ip_header\s+X-Real-IP;", conf)
    assert re.search(r"real_ip_recursive\s+off;", conf)
    assert re.findall(r"set_real_ip_from\s+(\S+);", conf) == ["172.30.10.0/24"]
