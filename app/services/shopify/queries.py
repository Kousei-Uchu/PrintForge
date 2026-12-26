"""GraphQL documents for the Shopify Admin API.

Every field below was checked against shopify.dev Admin GraphQL reference for version 2026-10:
Product: id title handle description descriptionHtml vendor productType tags status options{name values}
         variants(first, after) media(first) featuredMedia metafields updatedAt
ProductVariant: id sku title price selectedOptions{name value} position updatedAt inventoryItem{measurement{weight{value unit}}}
  (Weight: value Float!, unit WeightUnit! = GRAMS|KILOGRAMS|OUNCES|POUNDS; InventoryItem needs read_products or read_inventory;
   the Weight field list was checked 2026-11-18. Never run against a live store.)
ProductStatus: ACTIVE ARCHIVED DRAFT UNLISTED.  ProductSortKeys includes UPDATED_AT.
Deprecated fields (featuredImage, images, bodyHtml, variant.image, variant.barcode) are not used.
Pagination cap: Shopify limits paginated object arrays to 25,000 objects.
"""
from __future__ import annotations

STATUSES = ("ACTIVE", "DRAFT", "ARCHIVED", "UNLISTED")

SHOP_QUERY = """
query ForgeShop { shop { name myshopifyDomain currencyCode } }
"""

_VARIANT_FIELDS = """
id
sku
title
price
position
updatedAt
selectedOptions { name value }
inventoryItem { measurement { weight { value unit } } }
"""

PRODUCTS_PAGE = """
query ForgeProducts($first: Int!, $after: String, $query: String, $variantsFirst: Int!) {
  products(first: $first, after: $after, query: $query, sortKey: UPDATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      title
      handle
      description
      descriptionHtml
      vendor
      productType
      tags
      status
      updatedAt
      collections(first: 25) { nodes { id handle title } }
      options { name values }
      featuredMedia { preview { image { url altText } } }
      variants(first: $variantsFirst) {
        pageInfo { hasNextPage endCursor }
        nodes { %(variant)s }
      }
    }
  }
}
""" % {"variant": _VARIANT_FIELDS}

# Only used for products that have more variants than fit in the first page.
PRODUCT_VARIANTS_PAGE = """
query ForgeProductVariants($id: ID!, $first: Int!, $after: String) {
  product(id: $id) {
    variants(first: $first, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { %(variant)s }
    }
  }
}
""" % {"variant": _VARIANT_FIELDS}

# ---------------------------------------------------------------------------------------------------------------
# Write-back (spec 7.5). Checked against shopify.dev Admin GraphQL 2026-10 on 2026-11-18:
#   metafieldsSet(metafields: [MetafieldsSetInput!]!)  max 25 per call, atomic; input uses ownerId namespace key type value
#     compareDigest (null = "must not exist yet"); payload {metafields, userErrors{field message code elementIndex}}.
#   metafieldDefinitionCreate(definition: MetafieldDefinitionInput!)  input name namespace key description type ownerType.
#   metafieldDefinitions(ownerType, namespace, first)  node fields used: key namespace name type{name}.
# NOT confirmed against a live store (see DECISIONS D27): the exact response shape of Product.metafields(namespace:) with
# compareDigest, and the scope list a custom app needs (the docs say "same access as mutating the owner" = write_products).
# ---------------------------------------------------------------------------------------------------------------
METAFIELD_DEFINITIONS = """
query ForgeMetafieldDefinitions($namespace: String!) {
  metafieldDefinitions(ownerType: PRODUCT, namespace: $namespace, first: 50) {
    nodes { key namespace name type { name } }
  }
}
"""

METAFIELD_DEFINITION_CREATE = """
mutation ForgeMetafieldDefinitionCreate($definition: MetafieldDefinitionInput!) {
  metafieldDefinitionCreate(definition: $definition) {
    createdDefinition { key namespace name type { name } }
    userErrors { field message code }
  }
}
"""

PRODUCT_METAFIELDS = """
query ForgeProductMetafields($id: ID!, $namespace: String!) {
  product(id: $id) {
    id
    metafields(namespace: $namespace, first: 50) { nodes { key namespace type value compareDigest } }
  }
}
"""

METAFIELDS_SET = """
mutation ForgeMetafieldsSet($metafields: [MetafieldsSetInput!]!) {
  metafieldsSet(metafields: $metafields) {
    metafields { key namespace type value }
    userErrors { field message code elementIndex }
  }
}
"""
