import pytest

from app.catalogue.packs import parse_pack_size
from app.catalogue.schemas import ProductInfo
from app.ingestion.workbook import read_workbook
from tests.conftest import WORKBOOK_PATH


@pytest.fixture(scope="session")
def catalogue() -> list[ProductInfo]:
    """The real Product_Master as ProductInfo, without a database."""
    products = []
    for row in read_workbook(WORKBOOK_PATH).products:
        pack = parse_pack_size(row["pack_size"])
        products.append(
            ProductInfo(**row, pack_base_quantity=pack.base_quantity, pack_dimension=pack.dimension)
        )
    return products
