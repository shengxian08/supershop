from uuid import UUID


class ProductNotFoundError(Exception):
    code = "PRODUCT_NOT_FOUND"

    def __init__(self, product_id: UUID) -> None:
        self.product_id = product_id
        super().__init__("Product was not found.")
