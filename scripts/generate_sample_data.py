"""Generate the demo business datasets as CSV files in ``sample_data/``.

Six related tables (a small retail company) so multi-table questions can be
demonstrated: customers, products, orders, order_items, employees, departments.
Output is deterministic (fixed random seed). The CSVs are then loaded through
the normal upload pipeline (``scripts/load_sample_data.py`` or Settings page),
exactly like a user upload.

    python scripts/generate_sample_data.py
"""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "sample_data"

FIRST_NAMES = ["Aarav", "Priya", "Liam", "Emma", "Noah", "Olivia", "Mateo", "Sofia", "Yuki", "Hana", "Omar", "Layla",
               "Ethan", "Ava", "Lucas", "Mia", "Arjun", "Ananya", "Chen", "Mei", "Kwame", "Amara", "Diego", "Valentina",
               "Ivan", "Elena", "Samuel", "Grace", "Rohan", "Isha"]
LAST_NAMES = ["Sharma", "Patel", "Smith", "Johnson", "Garcia", "Martinez", "Tanaka", "Sato", "Haddad", "Mensah",
              "Kim", "Lee", "Brown", "Wilson", "Rossi", "Silva", "Novak", "Kowalski", "Nguyen", "Okafor", "Singh",
              "Gupta", "Clark", "Lopez"]
REGIONS = {
    "North": ["Delhi", "Chandigarh", "Lucknow", "Jaipur"],
    "South": ["Bengaluru", "Chennai", "Hyderabad", "Kochi"],
    "East": ["Kolkata", "Bhubaneswar", "Patna", "Guwahati"],
    "West": ["Mumbai", "Pune", "Ahmedabad", "Goa"],
}
SEGMENTS = ["Consumer", "Corporate", "Small Business"]
CATEGORIES = {
    "Electronics": [("Wireless Earbuds", 2999), ("Smartwatch", 8999), ("Bluetooth Speaker", 3499), ("Laptop Stand", 1499),
                    ("USB-C Hub", 2299), ("Mechanical Keyboard", 5499), ("Webcam HD", 3999), ("Power Bank", 1799)],
    "Furniture": [("Ergonomic Chair", 12999), ("Standing Desk", 24999), ("Bookshelf", 6999), ("Desk Lamp", 1999),
                  ("Filing Cabinet", 8499), ("Office Sofa", 32999)],
    "Office Supplies": [("Notebook Pack", 349), ("Gel Pens (12)", 299), ("Stapler", 249), ("Printer Paper", 599),
                        ("Whiteboard", 2499), ("Sticky Notes", 199), ("Desk Organizer", 899), ("Paper Shredder", 4999)],
    "Software": [("Antivirus 1Y", 1499), ("Office Suite 1Y", 5999), ("Cloud Backup 1Y", 2999), ("Design Tool 1Y", 9999)],
    "Apparel": [("Company Hoodie", 1599), ("Laptop Backpack", 2499), ("Running Shoes", 4499), ("Rain Jacket", 3299)],
}
DEPARTMENTS = [("Sales", "Mumbai"), ("Marketing", "Bengaluru"), ("Engineering", "Bengaluru"), ("Finance", "Delhi"),
               ("Human Resources", "Pune"), ("Operations", "Chennai"), ("Customer Support", "Hyderabad"),
               ("Product", "Bengaluru")]
JOB_TITLES = {
    "Sales": [("Sales Executive", 520000), ("Account Manager", 850000), ("Sales Director", 2200000)],
    "Marketing": [("Marketing Associate", 600000), ("Brand Manager", 1200000)],
    "Engineering": [("Software Engineer", 1100000), ("Senior Engineer", 1900000), ("Engineering Manager", 3200000)],
    "Finance": [("Accountant", 650000), ("Financial Analyst", 950000)],
    "Human Resources": [("HR Associate", 500000), ("HR Manager", 1100000)],
    "Operations": [("Operations Analyst", 700000), ("Logistics Manager", 1150000)],
    "Customer Support": [("Support Agent", 420000), ("Support Lead", 750000)],
    "Product": [("Product Analyst", 1000000), ("Product Manager", 2100000)],
}
STATUSES = [("Delivered", 0.82), ("Shipped", 0.07), ("Processing", 0.04), ("Cancelled", 0.05), ("Returned", 0.02)]
CHANNELS = [("Online", 0.6), ("Retail Store", 0.25), ("Phone", 0.15)]


def weighted(rng: random.Random, options: list[tuple[str, float]]) -> str:
    return rng.choices([o for o, _ in options], weights=[w for _, w in options], k=1)[0]


def random_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def write_csv(name: str, header: list[str], rows: list[list]) -> None:
    OUTPUT_DIR.mkdir(exist_ok=True)
    with open(OUTPUT_DIR / f"{name}.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    print(f"  {name}.csv: {len(rows)} rows")


def generate(seed: int = 42) -> None:
    rng = random.Random(seed)
    print(f"Writing sample datasets to {OUTPUT_DIR}")

    departments = [[i, name, location] for i, (name, location) in enumerate(DEPARTMENTS, start=1)]
    write_csv("departments", ["department_id", "department_name", "location"], departments)

    employees = []
    for employee_id in range(1, 61):
        department_id, department_name, _ = departments[0] if employee_id <= 18 else rng.choice(departments)
        title, base_salary = rng.choice(JOB_TITLES[department_name])
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        employees.append([
            employee_id, f"{first} {last}", f"{first}.{last}{employee_id}@example.com".lower(), department_id, title,
            int(base_salary * rng.uniform(0.85, 1.25) // 1000 * 1000),
            random_date(rng, date(2016, 1, 1), date(2024, 6, 30)).isoformat(), rng.choice(list(REGIONS)),
        ])
    write_csv("employees", ["employee_id", "full_name", "email", "department_id", "job_title", "salary", "hire_date",
                            "region"], employees)
    sales_reps = [e[0] for e in employees if e[3] == 1]

    customers = []
    for customer_id in range(1, 301):
        region = rng.choice(list(REGIONS))
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        customers.append([
            customer_id, f"{first} {last}", f"{first}.{last}.{customer_id}@example.com".lower(),
            rng.choice(REGIONS[region]), region, weighted(rng, [(s, w) for s, w in zip(SEGMENTS, (0.55, 0.3, 0.15))]),
            random_date(rng, date(2022, 1, 1), date(2025, 6, 30)).isoformat(),
        ])
    write_csv("customers", ["customer_id", "customer_name", "email", "city", "region", "segment", "signup_date"], customers)

    products = []
    product_id = 0
    for category, items in CATEGORIES.items():
        for name, price in items:
            product_id += 1
            products.append([product_id, name, category, f"{price:.2f}", f"{price * rng.uniform(0.45, 0.7):.2f}"])
    write_csv("products", ["product_id", "product_name", "category", "unit_price", "unit_cost"], products)

    # Some customers buy much more often than others (realistic long tail).
    customer_weights = [rng.paretovariate(1.6) for _ in customers]
    orders, items = [], []
    order_item_id = 0
    for order_id in range(1, 2501):
        customer = rng.choices(customers, weights=customer_weights, k=1)[0]
        signup = date.fromisoformat(customer[6])
        start = max(signup, date(2024, 1, 1))
        order_date = random_date(rng, start, date(2025, 12, 31)) if start < date(2025, 12, 31) else date(2025, 12, 31)
        # Mild seasonality: more orders in Oct-Dec.
        if order_date.month < 10 and rng.random() < 0.15:
            order_date = order_date.replace(month=rng.choice([10, 11, 12]), day=min(order_date.day, 28))
        orders.append([order_id, customer[0], rng.choice(sales_reps), order_date.isoformat(), weighted(rng, STATUSES),
                       weighted(rng, CHANNELS)])
        for product in rng.sample(products, k=rng.choices([1, 2, 3, 4], weights=[0.4, 0.3, 0.2, 0.1])[0]):
            order_item_id += 1
            quantity = rng.choices([1, 2, 3, 5, 10], weights=[0.55, 0.2, 0.12, 0.08, 0.05])[0]
            discount = rng.choices([0, 0.05, 0.1, 0.15], weights=[0.6, 0.2, 0.15, 0.05])[0]
            items.append([order_item_id, order_id, product[0], quantity, product[3], f"{discount:.2f}"])
    write_csv("orders", ["order_id", "customer_id", "employee_id", "order_date", "status", "sales_channel"], orders)
    write_csv("order_items", ["order_item_id", "order_id", "product_id", "quantity", "unit_price", "discount"], items)


if __name__ == "__main__":
    generate()
