import os
import sqlite3
import uuid
from datetime import datetime
from functools import wraps
from io import BytesIO

from flask import (
    Flask, render_template, request, redirect, url_for, flash, session,
    send_file, abort, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-key-before-deployment")
DB_PATH = os.path.join(os.path.dirname(__file__), "vegetable.db")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS admins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT UNIQUE NOT NULL,
        address TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        category TEXT DEFAULT '',
        price REAL NOT NULL DEFAULT 0,
        stock INTEGER NOT NULL DEFAULT 0,
        unit TEXT NOT NULL DEFAULT 'กก.',
        created_at TEXT NOT NULL,
        farm TEXT NOT NULL DEFAULT '',
        vegetable TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_no TEXT UNIQUE NOT NULL,
        customer_id INTEGER NOT NULL,
        total REAL NOT NULL,
        status TEXT NOT NULL DEFAULT 'รอชำระ',
        created_at TEXT NOT NULL,
        FOREIGN KEY(customer_id) REFERENCES customers(id)
    );
    CREATE TABLE IF NOT EXISTS invoice_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL,
        product_id INTEGER,
        product_name TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        unit_price REAL NOT NULL,
        subtotal REAL NOT NULL,
        FOREIGN KEY(invoice_id) REFERENCES invoices(id),
        FOREIGN KEY(product_id) REFERENCES products(id)
    );
    """)
    # Migrate both the previous admin database and the original storefront database.
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    additions = {
        "name": "TEXT NOT NULL DEFAULT ''", "category": "TEXT DEFAULT ''",
        "farm": "TEXT NOT NULL DEFAULT ''", "vegetable": "TEXT NOT NULL DEFAULT ''",
        "unit": "TEXT NOT NULL DEFAULT 'กก.'", "created_at": "TEXT NOT NULL DEFAULT ''"
    }
    for col, declaration in additions.items():
        if col not in pcols:
            conn.execute(f"ALTER TABLE products ADD COLUMN {col} {declaration}")
    conn.execute("UPDATE products SET vegetable=name WHERE vegetable='' AND name<>''")
    conn.execute("UPDATE products SET name=vegetable WHERE name='' AND vegetable<>''")
    conn.execute("UPDATE products SET farm=category WHERE farm='' AND category<>''")
    conn.execute("UPDATE products SET category=farm WHERE category='' AND farm<>''")

    # The first storefront version had an orders table without customer/invoice links.
    # Preserve that old table under a backup name before creating the integrated schema.
    order_cols = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    needed = {"id", "order_code", "invoice_id", "customer_id", "product_id", "farm",
              "vegetable", "quantity", "unit_price", "total", "created_at"}
    if order_cols and not needed.issubset(order_cols):
        backup = "orders_legacy_" + datetime.now().strftime("%Y%m%d%H%M%S")
        conn.execute(f"ALTER TABLE orders RENAME TO {backup}")
    conn.execute("""CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT, order_code TEXT NOT NULL,
        invoice_id INTEGER NOT NULL, customer_id INTEGER NOT NULL,
        product_id INTEGER NOT NULL, farm TEXT NOT NULL, vegetable TEXT NOT NULL,
        quantity REAL NOT NULL, unit_price REAL NOT NULL, total REAL NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(invoice_id) REFERENCES invoices(id),
        FOREIGN KEY(customer_id) REFERENCES customers(id),
        FOREIGN KEY(product_id) REFERENCES products(id)
    )""")
    admin = conn.execute("SELECT id FROM admins WHERE username = ?", ("admin",)).fetchone()
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        seeds = [("สวนลุงสมชาย (เชียงใหม่)", "ผักกาดขาว", 25, 50),
                 ("ไร่ป้าศรี (นครปฐม)", "คะน้าฮ่องกง", 30, 40),
                 ("ฟาร์มออร์แกนิก (ราชบุรี)", "ผักสลัดกรีนโอ๊ค", 45, 30),
                 ("สวนเกษตรพอเพียง (เพชรบูรณ์)", "กะหล่ำปลี", 20, 60),
                 ("วิสาหกิจชุมชน (สิงห์บุรี)", "ผักบุ้งจีน", 15, 80)]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        conn.executemany("INSERT INTO products(name,category,farm,vegetable,price,stock,unit,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         [(v,f,f,v,price,stock,"กก.",now) for f,v,price,stock in seeds])
    admin = conn.execute("SELECT id FROM admins WHERE username = ?", ("admin",)).fetchone()
    if not admin:
        conn.execute(
            "INSERT INTO admins(username, password_hash) VALUES(?, ?)",
            ("admin", generate_password_hash("Admin@12345"))
        )
    conn.commit()
    conn.close()


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("admin_id"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper


def customer_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("customer_id"):
            return redirect(url_for("customer_login"))
        return fn(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_globals():
    return {"admin_logged_in": bool(session.get("admin_id")),
            "customer_logged_in": bool(session.get("customer_id"))}


@app.route("/")
def index():
    return redirect(url_for("customer_home") if session.get("customer_id") else url_for("customer_login"))


# ---------------- CUSTOMER ACCOUNT ----------------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        password = request.form.get("password", "")
        if not all([name, phone, address, password]):
            flash("กรุณากรอกข้อมูลให้ครบทุกช่อง", "error")
        elif len(password) < 8:
            flash("รหัสผ่านต้องมีอย่างน้อย 8 ตัวอักษร", "error")
        else:
            conn = db()
            try:
                conn.execute(
                    "INSERT INTO customers(name, phone, address, password_hash, created_at) VALUES(?,?,?,?,?)",
                    (name, phone, address, generate_password_hash(password), datetime.now().strftime("%Y-%m-%d %H:%M"))
                )
                conn.commit()
                flash("สมัครสมาชิกสำเร็จ กรุณาเข้าสู่ระบบ", "success")
                return redirect(url_for("customer_login"))
            except sqlite3.IntegrityError:
                flash("เบอร์โทรศัพท์นี้ถูกใช้สมัครสมาชิกแล้ว", "error")
            finally:
                conn.close()
    return render_template("register.html")


@app.route("/customer/login", methods=["GET", "POST"])
def customer_login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        conn = db()
        customer = conn.execute("SELECT * FROM customers WHERE phone = ?", (phone,)).fetchone()
        conn.close()
        if customer and check_password_hash(customer["password_hash"], password):
            session.clear()
            session["customer_id"] = customer["id"]
            session["customer_name"] = customer["name"]
            return redirect(url_for("customer_home"))
        flash("เบอร์โทรศัพท์หรือรหัสผ่านไม่ถูกต้อง", "error")
    return render_template("customer_login.html")


@app.route("/customer")
@customer_required
def customer_home():
    conn = db()
    customer = conn.execute("SELECT * FROM customers WHERE id=?", (session["customer_id"],)).fetchone()
    conn.close()
    return render_template("index.html", customer=customer)


@app.route("/customer/logout")
def customer_logout():
    session.pop("customer_id", None)
    session.pop("customer_name", None)
    flash("ออกจากระบบลูกค้าแล้ว", "success")
    return redirect(url_for("customer_login"))


# ---------------- ADMIN ACCOUNT ----------------
@app.route("/admin")
def admin_index():
    return redirect(url_for("admin_dashboard") if session.get("admin_id") else url_for("admin_login"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = db()
        admin = conn.execute("SELECT * FROM admins WHERE username=?", (username,)).fetchone()
        conn.close()
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["admin_id"] = admin["id"]
            session["admin_username"] = admin["username"]
            return redirect(url_for("admin_dashboard"))
        flash("ชื่อผู้ใช้หรือรหัสผ่านแอดมินไม่ถูกต้อง", "error")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    flash("ออกจากระบบหลังบ้านแล้ว", "success")
    return redirect(url_for("admin_login"))


@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    conn = db()
    stats = {
        "products": conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "customers": conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0],
        "invoices": conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0],
        "sales": conn.execute("SELECT COALESCE(SUM(total),0) FROM invoices").fetchone()[0],
        "low_stock": conn.execute("SELECT COUNT(*) FROM products WHERE stock <= 5").fetchone()[0],
    }
    latest = conn.execute("""
        SELECT i.*, c.name AS customer_name
        FROM invoices i JOIN customers c ON c.id=i.customer_id
        ORDER BY i.id DESC LIMIT 8
    """).fetchall()
    low_products = conn.execute("SELECT * FROM products WHERE stock <= 5 ORDER BY stock").fetchall()
    conn.close()
    return render_template("dashboard.html", stats=stats, latest=latest, low_products=low_products)


# ---------------- PRODUCT CRUD / STOCK ----------------
@app.route("/admin/products")
@admin_required
def products():
    conn = db()
    rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("products.html", products=rows)


@app.route("/admin/products/add", methods=["GET", "POST"])
@app.route("/admin/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def product_form(product_id=None):
    conn = db()
    product = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone() if product_id else None
    if product_id and not product:
        conn.close()
        abort(404)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        category = request.form.get("category", "").strip()
        unit = request.form.get("unit", "กก.").strip()
        try:
            price = float(request.form.get("price", "0"))
            stock = int(request.form.get("stock", "0"))
            if not name or price < 0 or stock < 0:
                raise ValueError()
        except ValueError:
            flash("กรุณาตรวจสอบชื่อสินค้า ราคา และจำนวนคงเหลือ", "error")
            conn.close()
            return render_template("product_form.html", product=product)
        if product_id:
            conn.execute("UPDATE products SET name=?,category=?,price=?,stock=?,unit=? WHERE id=?",
                         (name, category, price, stock, unit, product_id))
            flash("แก้ไขสินค้าเรียบร้อย", "success")
        else:
            conn.execute("INSERT INTO products(name,category,price,stock,unit,created_at) VALUES(?,?,?,?,?,?)",
                         (name, category, price, stock, unit, datetime.now().strftime("%Y-%m-%d %H:%M")))
            flash("เพิ่มสินค้าเรียบร้อย", "success")
        conn.commit()
        conn.close()
        return redirect(url_for("products"))
    conn.close()
    return render_template("product_form.html", product=product)


@app.post("/admin/products/<int:product_id>/delete")
@admin_required
def product_delete(product_id):
    conn = db()
    used = conn.execute("SELECT COUNT(*) FROM invoice_items WHERE product_id=?", (product_id,)).fetchone()[0]
    if used:
        flash("สินค้านี้อยู่ในใบแจ้งหนี้เก่า จึงลบไม่ได้ สามารถแก้ไขจำนวนคงเหลือเป็น 0 ได้", "error")
    else:
        conn.execute("DELETE FROM products WHERE id=?", (product_id,))
        conn.commit()
        flash("ลบสินค้าเรียบร้อย", "success")
    conn.close()
    return redirect(url_for("products"))


# ---------------- CUSTOMER DATA (PASSWORD CONFIRMATION) ----------------
@app.route("/admin/customers", methods=["GET", "POST"])
@admin_required
def customers():
    verified = session.get("customer_data_verified_until", 0) > datetime.now().timestamp()
    if request.method == "POST":
        password = request.form.get("admin_password", "")
        conn = db()
        admin = conn.execute("SELECT * FROM admins WHERE id=?", (session["admin_id"],)).fetchone()
        conn.close()
        if admin and check_password_hash(admin["password_hash"], password):
            session["customer_data_verified_until"] = datetime.now().timestamp() + 300
            verified = True
            flash("ยืนยันตัวตนสำเร็จ เปิดดูข้อมูลลูกค้าได้ 5 นาที", "success")
        else:
            flash("รหัสผ่านแอดมินไม่ถูกต้อง", "error")
    conn = db()
    rows = conn.execute("SELECT id,name,phone,address,created_at FROM customers ORDER BY id DESC").fetchall() if verified else []
    conn.close()
    return render_template("customers.html", customers=rows, verified=verified)


# ---------------- INVOICES ----------------
@app.route("/admin/invoices")
@admin_required
def invoices():
    conn = db()
    rows = conn.execute("""
        SELECT i.*, c.name AS customer_name, c.phone
        FROM invoices i JOIN customers c ON c.id=i.customer_id
        ORDER BY i.id DESC
    """).fetchall()
    conn.close()
    return render_template("invoices.html", invoices=rows)


@app.route("/admin/invoices/create", methods=["GET", "POST"])
@admin_required
def invoice_create():
    conn = db()
    customers_list = conn.execute("SELECT id,name,phone FROM customers ORDER BY name").fetchall()
    products_list = conn.execute("SELECT * FROM products WHERE stock > 0 ORDER BY name").fetchall()
    if request.method == "POST":
        customer_id = request.form.get("customer_id", type=int)
        product_id = request.form.get("product_id", type=int)
        quantity = request.form.get("quantity", type=int)
        customer = conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        product = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        if not customer or not product or not quantity or quantity < 1 or quantity > product["stock"]:
            flash("ข้อมูลลูกค้าหรือสินค้าไม่ถูกต้อง หรือสินค้าในคลังไม่เพียงพอ", "error")
        else:
            total = product["price"] * quantity
            invoice_no = "INV" + datetime.now().strftime("%Y%m%d%H%M%S%f")
            cur = conn.execute(
                "INSERT INTO invoices(invoice_no,customer_id,total,status,created_at) VALUES(?,?,?,?,?)",
                (invoice_no, customer_id, total, "รอชำระ", datetime.now().strftime("%Y-%m-%d %H:%M"))
            )
            invoice_id = cur.lastrowid
            conn.execute(
                "INSERT INTO invoice_items(invoice_id,product_id,product_name,quantity,unit_price,subtotal) VALUES(?,?,?,?,?,?)",
                (invoice_id, product_id, product["name"], quantity, product["price"], total)
            )
            conn.execute("UPDATE products SET stock=stock-? WHERE id=?", (quantity, product_id))
            conn.commit()
            conn.close()
            flash("สร้างใบแจ้งหนี้และปรับสต็อกสินค้าแล้ว", "success")
            return redirect(url_for("invoice_print", invoice_id=invoice_id))
    conn.close()
    return render_template("invoice_form.html", customers=customers_list, products=products_list)


@app.route("/admin/invoices/<int:invoice_id>/print")
@admin_required
def invoice_print(invoice_id):
    conn = db()
    invoice = conn.execute("""
        SELECT i.*, c.name AS customer_name, c.phone, c.address
        FROM invoices i JOIN customers c ON c.id=i.customer_id WHERE i.id=?
    """, (invoice_id,)).fetchone()
    items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id=?", (invoice_id,)).fetchall()
    conn.close()
    if not invoice:
        abort(404)
    return render_template("invoice_print.html", invoice=invoice, items=items)


@app.route("/admin/invoices/<int:invoice_id>/pdf")
@admin_required
def invoice_pdf(invoice_id):
    conn = db()
    invoice = conn.execute("""
        SELECT i.*, c.name AS customer_name, c.phone, c.address
        FROM invoices i JOIN customers c ON c.id=i.customer_id WHERE i.id=?
    """, (invoice_id,)).fetchone()
    items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id=?", (invoice_id,)).fetchall()
    conn.close()
    if not invoice:
        abort(404)

    # PDF uses a Unicode CID font for Thai text.
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    pdf.setTitle(f"Invoice {invoice['invoice_no']}")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(50, 790, "VEGETABLE SHOP - INVOICE")
    pdf.setFont("Helvetica", 11)
    y = 755
    for line in [
        f"Invoice: {invoice['invoice_no']}",
        f"Date: {invoice['created_at']}",
        f"Customer: {invoice['customer_name']}",
        f"Phone: {invoice['phone']}",
        f"Address: {invoice['address']}",
        "",
        "Item                         Qty       Unit price       Total",
    ]:
        pdf.drawString(50, y, line[:110])
        y -= 22
    for item in items:
        line = f"{item['product_name'][:25]:25} {item['quantity']:>4}       {item['unit_price']:>8.2f}       {item['subtotal']:>8.2f}"
        pdf.drawString(50, y, line)
        y -= 22
    y -= 10
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(50, y, f"Grand total: {invoice['total']:.2f} THB")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(50, 70, "Thank you for shopping with us.")
    pdf.save()
    output.seek(0)
    return send_file(output, mimetype="application/pdf", as_attachment=True,
                     download_name=f"{invoice['invoice_no']}.pdf")


@app.post("/admin/invoices/<int:invoice_id>/status")
@admin_required
def invoice_status(invoice_id):
    status = request.form.get("status", "รอชำระ")
    if status not in ["รอชำระ", "ชำระแล้ว", "ยกเลิก"]:
        abort(400)
    conn = db()
    conn.execute("UPDATE invoices SET status=? WHERE id=?", (status, invoice_id))
    conn.commit()
    conn.close()
    flash("ปรับสถานะใบแจ้งหนี้แล้ว", "success")
    return redirect(url_for("invoices"))


# ---------------- CUSTOMER STOREFRONT API ----------------
@app.get("/api/products")
@customer_required
def api_products():
    conn = db()
    rows = conn.execute("SELECT id, farm, vegetable, price, stock FROM products ORDER BY id").fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.get("/api/summary")
@customer_required
def api_summary():
    conn = db()
    cid = session["customer_id"]
    total = conn.execute("SELECT COALESCE(SUM(total),0) FROM invoices WHERE customer_id=? AND status!='ยกเลิก'", (cid,)).fetchone()[0]
    count = conn.execute("SELECT COUNT(*) FROM invoices WHERE customer_id=?", (cid,)).fetchone()[0]
    conn.close()
    return jsonify({"total_sales": total, "order_count": count})


@app.get("/api/orders")
@customer_required
def api_orders():
    conn = db()
    rows = conn.execute("SELECT id,order_code,farm,vegetable,quantity,unit_price,total,created_at FROM orders WHERE customer_id=? ORDER BY id DESC", (session["customer_id"],)).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.post("/api/orders")
@customer_required
def api_create_order():
    data = request.get_json(silent=True) or {}
    raw_items = data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify(success=False, message="กรุณาเพิ่มสินค้าในตะกร้าก่อน"), 400
    quantities = {}
    try:
        for item in raw_items:
            pid, qty = int(item.get("product_id", 0)), float(item.get("quantity", 0))
            if pid <= 0 or qty <= 0:
                raise ValueError()
            quantities[pid] = quantities.get(pid, 0) + qty
    except (TypeError, ValueError, AttributeError):
        return jsonify(success=False, message="ข้อมูลสินค้าไม่ถูกต้อง"), 400

    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prepared, grand_total = [], 0
        for pid, qty in quantities.items():
            product = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
            if not product:
                conn.rollback()
                return jsonify(success=False, message="ไม่พบสินค้าบางรายการ กรุณารีเฟรชหน้าเว็บ"), 404
            if qty > float(product["stock"]):
                conn.rollback()
                return jsonify(success=False, message=f"{product['vegetable'] or product['name']} มีสต็อกไม่พอ เหลือ {product['stock']:g} กก."), 400
            line_total = round(qty * float(product["price"]), 2)
            prepared.append((product, qty, line_total))
            grand_total += line_total

        grand_total = round(grand_total, 2)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        order_code = "VS-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4].upper()
        invoice_no = "INV" + datetime.now().strftime("%Y%m%d%H%M%S%f")
        cur = conn.execute("INSERT INTO invoices(invoice_no,customer_id,total,status,created_at) VALUES(?,?,?,?,?)",
                           (invoice_no, session["customer_id"], grand_total, "รอชำระ", now))
        invoice_id = cur.lastrowid
        for product, qty, line_total in prepared:
            vegetable = product["vegetable"] or product["name"]
            farm = product["farm"] or product["category"]
            conn.execute("UPDATE products SET stock=stock-? WHERE id=?", (qty, product["id"]))
            conn.execute("INSERT INTO invoice_items(invoice_id,product_id,product_name,quantity,unit_price,subtotal) VALUES(?,?,?,?,?,?)",
                         (invoice_id, product["id"], vegetable, qty, product["price"], line_total))
            conn.execute("""INSERT INTO orders(order_code,invoice_id,customer_id,product_id,farm,vegetable,quantity,unit_price,total,created_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?)""",
                         (order_code, invoice_id, session["customer_id"], product["id"], farm, vegetable, qty, product["price"], line_total, now))
        conn.commit()
        return jsonify(success=True, message="สั่งซื้อสำเร็จ บันทึกใบแจ้งหนี้และตัดสต็อกแล้ว",
                       order_code=order_code, total=grand_total, item_count=len(prepared))
    except Exception:
        conn.rollback()
        app.logger.exception("Order transaction failed")
        return jsonify(success=False, message="บันทึกคำสั่งซื้อไม่สำเร็จ กรุณาลองใหม่"), 500
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
