class OrderNotFoundError(Exception):
    code = "ORDER_NOT_FOUND"

    def __init__(self, order_no: str) -> None:
        self.order_no = order_no
        super().__init__("Order was not found.")
