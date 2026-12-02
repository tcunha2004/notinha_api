from pydantic import BaseModel, Field


class Grouping(BaseModel):
    """The list item of one product name"""

    name: str = Field(description="The product name exactly as given in <new_names>")
    item: str = Field(
        description="The shopping-list item: an existing item exactly as written, or a new short generic name"
    )


class GroupingResponse(BaseModel):
    """The list item of every new product name"""

    groups: list[Grouping] = Field(
        default_factory=list, description="One entry per new name"
    )
