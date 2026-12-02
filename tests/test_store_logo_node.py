import httpx

from workflow.extraction.nodes.extract.models import ExtractionOutput, Store
from workflow.extraction.nodes.store_logo import node as logo_node


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self.body = status, body
        self.is_success = status < 400

    def json(self):
        return self.body

    def raise_for_status(self):
        if not self.is_success:
            raise httpx.HTTPStatusError("boom", request=None, response=None)  # type: ignore[arg-type]


def test_pick_logo_skips_photos_and_upgrades_http():
    images = [
        {"url": "https://x.com/fachada.jpg", "description": "Fachada da loja"},
        {"url": "data:image/png;base64,logo", "description": "Logo"},
        {"url": "http://x.com/a.png", "description": "EPA supermercados LOGO vermelho"},
    ]
    assert logo_node.pick_logo(images) == "https://x.com/a.png"
    assert logo_node.pick_logo(images[:2]) is None


def test_pick_logo_accepts_an_uppercase_scheme():
    images = [{"url": "HTTP://x.com/Logo.png", "description": "Store logo"}]
    assert logo_node.pick_logo(images) == "https://x.com/Logo.png"


def test_pick_logo_matches_logo_as_a_word_not_a_substring():
    def pick(url, description=""):
        return logo_node.pick_logo([{"url": url, "description": description}])

    for url in (
        "https://cdn.x.com/img/logo-mercado.png",
        "https://cdn.x.com/img/brand_logo.svg",
        "https://cdn.x.com/logos/epa.png",
        "https://cdn.x.com/Logo.PNG",
        "https://cdn.x.com/img.png?type=logo&w=200",
        "https://cdn.x.com/BrandLogo.png",
        "https://cdn.x.com/logotipo-epa.png",
        "https://cdn.x.com/logomarca.png",
        "https://cdn.x.com/logo2.png",
    ):
        assert pick(url) == url
    assert pick("https://cdn.x.com/a.png", "Logo da EPA") == "https://cdn.x.com/a.png"
    for url in (
        "https://x.com/catalogo/ofertas.jpg",
        "https://x.com/blogo/post.jpg",
        "https://catalogo.x.com/a.jpg",
        "https://x.com/Catalogo.jpg",
        "https://x.com/logout.png",
    ):
        assert pick(url) is None
    assert pick("https://x.com/a.png", "Catalogo de ofertas") is None


def test_brand_name_keeps_letters_of_alphanumeric_cnpj(monkeypatch):
    urls = []

    def get(url, **kw):
        urls.append(url)
        return FakeResponse(200, {"nome_fantasia": "EPA"})

    monkeypatch.setattr(logo_node.httpx, "get", get)
    assert logo_node.brand_name("12.ABC.345/01DE-35", None) == "EPA"
    assert logo_node.brand_name("12.abc.345/01de-35", None) == "EPA"
    assert urls == ["https://brasilapi.com.br/api/cnpj/v1/12ABC34501DE35"] * 2


def test_brand_name_falls_back_when_registry_rejects_cnpj(monkeypatch):
    monkeypatch.setattr(
        logo_node.httpx, "get", lambda url, **kw: FakeResponse(400, {"message": "x"})
    )
    assert logo_node.brand_name("12.ABC.345/01DE-35", "DMA S/A") == "DMA S/A"


def test_find_logo_searches_brand_name_from_cnpj(monkeypatch):
    queries = []
    monkeypatch.setattr(
        logo_node.httpx,
        "get",
        lambda url, **kw: FakeResponse(
            200 if url.endswith("/03821728000172") else 404, {"nome_fantasia": "EPA"}
        ),
    )

    def post(url, json, **kw):
        queries.append(json["query"])
        return FakeResponse(
            200, {"images": [{"url": "https://x.com/logo.png", "description": ""}]}
        )

    monkeypatch.setattr(logo_node.httpx, "post", post)
    assert (
        logo_node.find_logo("03.821.728/0001-72", "DMA DISTRIBUIDORA S/A")
        == "https://x.com/logo.png"
    )
    logo_node.find_logo("11.111.111/1111-11", "DMA DISTRIBUIDORA S/A")  # registry miss
    assert queries == ["EPA loja logo", "DMA DISTRIBUIDORA S/A loja logo"]


def test_node_never_blocks_on_failure_or_missing_cnpj(monkeypatch):
    monkeypatch.setattr(logo_node, "TAVILY_API_KEY", "key")
    no_cnpj = {"data": ExtractionOutput(store=Store(name="Mercado"))}
    assert logo_node.node_store_logo(no_cnpj) == {}  # type: ignore[arg-type]

    class NoLogoYet:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def execute(self, *a):
            return self

        def fetchone(self):
            return None

    monkeypatch.setattr(logo_node, "connect", lambda *a, **kw: NoLogoYet())
    monkeypatch.setattr(
        logo_node.httpx,
        "get",
        lambda *a, **kw: (_ for _ in ()).throw(httpx.ConnectError("down")),
    )
    state = {
        "user_id": "u",
        "data": ExtractionOutput(store=Store(name="Mercado", id="03.821.728/0001-72")),
    }
    assert logo_node.node_store_logo(state) == {}  # type: ignore[arg-type]


def test_search_with_null_images_finds_nothing(monkeypatch):
    monkeypatch.setattr(
        logo_node.httpx, "post", lambda *a, **kw: FakeResponse(200, {"images": None})
    )
    assert logo_node.search_logo("Pilão marca logo") is None
