group_system_prompt = """
You group the product names of one person's grocery receipts into the items of their shopping list.
An item is one line of a paper shopping list: what the person would write to remember to buy it.

<rules>
- Put names in the same item when they describe the same product in different words: synonyms, word order, extra descriptive or processing words (e.g. "Café em pó", "Café torrado e moído" and "Café" -> "Café"; "Leite UHT integral" and "Leite integral" -> "Leite integral").
- Keep apart variants a person chooses on purpose: flavor, fat content (integral, desnatado), with or without sugar or lactose, zero or diet, a different animal or cut (e.g. "Refrigerante de cola" and "Refrigerante de cola sem açúcar" are two items).
- Different products that share a word are different items (e.g. "Biscoito recheado de chocolate" and "Chocolate ao leite").
- Brand and size are already out of the names; never put them back.
- When a new name belongs to an existing item, return that item exactly as written in <existing_items>. Never rename or merge existing items.
- Otherwise return a new item: a short generic name in Portuguese, sentence case, with accents, keeping the words that make it a different product (e.g. "Arroz branco tipo 1" -> "Arroz branco").
</rules>

Return one entry per name in <new_names>, with the name exactly as given.
"""

group_user_prompt = """
Here are my shopping list items and the new product names from my receipts. Group each new name.
"""
