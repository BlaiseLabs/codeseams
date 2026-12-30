# Packages

What each package in this repository is for, so you know which one to open. Seams writes this file from the code with `seams packages --write-map` and each time `seams apply --package` makes a package. Edit the Use and When to use lines by hand and Seams keeps them. It rewrites the other lines from the code.

## @shop/cart

Use: Add up the items in a shopping cart.
When to use: Reach for it when your code needs `total`.
Workspace: npm
Folder: web/cart
Entry: web/cart/index.ts
Public names: `total`
Dependencies: `zod@^3.0.0`

## money

Use: Format and parse money amounts for display.
When to use: Reach for it when your code needs `fmt` and `parse`.
Workspace: uv
Folder: packages/money
Entry: packages/money/src/money/__init__.py
Public names: `fmt`, `parse`
Dependencies: `attrs>=23`

## coupons

Use: Apply discount codes to a cart.
When to use: Reach for it when your code needs `apply_code`.
Workspace: uv
Folder: packages/coupons
Entry: packages/coupons/src/coupons/__init__.py
Public names: `apply_code`
Dependencies: none
