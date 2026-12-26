import os, sqlite3, secrets
from functools import wraps
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-production-" + secrets.token_hex(8))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(os.path.dirname(__file__), "finguard.db"))

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS profile(user_id INTEGER PRIMARY KEY,monthly_income REAL DEFAULT 0,monthly_expenses REAL DEFAULT 0,FOREIGN KEY(user_id) REFERENCES users(id));
        CREATE TABLE IF NOT EXISTS loans(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,name TEXT NOT NULL,principal REAL NOT NULL,annual_rate REAL NOT NULL,tenure_months INTEGER NOT NULL,emi REAL NOT NULL,outstanding REAL NOT NULL,due_day INTEGER DEFAULT 5);
        CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,kind TEXT NOT NULL,category TEXT NOT NULL,amount REAL NOT NULL,note TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS goals(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,name TEXT NOT NULL,target REAL NOT NULL,saved REAL DEFAULT 0,target_date TEXT);
        CREATE TABLE IF NOT EXISTS sim_trades(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,asset TEXT NOT NULL,amount REAL NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        # Add profile rows for any existing users created by an earlier version.
        con.execute("INSERT OR IGNORE INTO profile(user_id) SELECT id FROM users")

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def money(v):
    return "₹{:,.2f}".format(float(v or 0))
app.jinja_env.globals["money"] = money

@app.route("/")
def home():
    return render_template("landing.html")

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        email=request.form.get("email","").strip().lower()
        password=request.form.get("password","")
        if not email or len(password)<8:
            flash("Enter a valid email and a password of at least 8 characters.","error")
        else:
            try:
                with db() as con:
                    cur=con.execute("INSERT INTO users(email,password_hash) VALUES(?,?)",(email,generate_password_hash(password)))
                    con.execute("INSERT INTO profile(user_id) VALUES(?)",(cur.lastrowid,))
                flash("Account created. Please sign in.","success")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("An account with this email already exists.","error")
    return render_template("auth.html",mode="register")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method=="POST":
        email=request.form.get("email","").strip().lower()
        password=request.form.get("password","")
        with db() as con:
            user=con.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if user and check_password_hash(user["password_hash"],password):
            session.clear(); session["user_id"]=user["id"]; session["email"]=user["email"]
            return redirect(url_for("dashboard"))
        flash("Email or password is incorrect.","error")
    return render_template("auth.html",mode="login")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

def calculate_emi(principal, annual_rate, months):
    if months<=0 or principal<0 or annual_rate<0: raise ValueError("Invalid loan values")
    r=annual_rate/1200
    return principal/months if r==0 else principal*r*(1+r)**months/((1+r)**months-1)

@app.route("/dashboard")
@login_required
def dashboard():
    uid=session["user_id"]
    with db() as con:
        profile=con.execute("SELECT * FROM profile WHERE user_id=?",(uid,)).fetchone()
        loans=con.execute("SELECT * FROM loans WHERE user_id=? ORDER BY id DESC",(uid,)).fetchall()
        txns=con.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 12",(uid,)).fetchall()
        goals=con.execute("SELECT * FROM goals WHERE user_id=? ORDER BY id DESC",(uid,)).fetchall()
        trades=con.execute("SELECT * FROM sim_trades WHERE user_id=? ORDER BY id DESC",(uid,)).fetchall()
    emi_total=sum(float(x["emi"]) for x in loans)
    income=float(profile["monthly_income"] or 0); expenses=float(profile["monthly_expenses"] or 0)
    remaining=income-expenses-emi_total
    ratio=(emi_total/income*100) if income else 0
    return render_template("dashboard.html",profile=profile,loans=loans,txns=txns,goals=goals,trades=trades,
        income=income,expenses=expenses,emi_total=emi_total,remaining=remaining,ratio=ratio,money=money)

@app.route("/profile",methods=["POST"])
@login_required
def save_profile():
    try:
        income=max(0,float(request.form.get("income",0) or 0)); expenses=max(0,float(request.form.get("expenses",0) or 0))
        with db() as con: con.execute("UPDATE profile SET monthly_income=?,monthly_expenses=? WHERE user_id=?",(income,expenses,session["user_id"]))
        flash("Monthly profile updated.","success")
    except ValueError: flash("Enter valid amounts.","error")
    return redirect(url_for("dashboard")+"#money")

@app.route("/loans/add",methods=["POST"])
@login_required
def add_loan():
    try:
        name=request.form.get("name","").strip(); p=float(request.form.get("principal",0)); rate=float(request.form.get("rate",0)); months=int(request.form.get("months",0)); day=int(request.form.get("due_day",5))
        if not name or p<=0 or months<=0 or rate<0 or not 1<=day<=28: raise ValueError()
        emi=calculate_emi(p,rate,months)
        with db() as con: con.execute("INSERT INTO loans(user_id,name,principal,annual_rate,tenure_months,emi,outstanding,due_day) VALUES(?,?,?,?,?,?,?,?)",(session["user_id"],name,p,rate,months,emi,p,day))
        flash("Loan added and estimated EMI calculated.","success")
    except (ValueError,TypeError): flash("Please enter valid loan details.","error")
    return redirect(url_for("dashboard")+"#loans")

@app.route("/loans/delete/<int:loan_id>",methods=["POST"])
@login_required
def delete_loan(loan_id):
    with db() as con: con.execute("DELETE FROM loans WHERE id=? AND user_id=?",(loan_id,session["user_id"]))
    return redirect(url_for("dashboard")+"#loans")

@app.route("/transactions/add",methods=["POST"])
@login_required
def add_transaction():
    try:
        kind=request.form.get("kind"); category=request.form.get("category","").strip(); amount=float(request.form.get("amount",0)); note=request.form.get("note","").strip()
        if kind not in ("income","expense") or not category or amount<=0: raise ValueError()
        with db() as con: con.execute("INSERT INTO transactions(user_id,kind,category,amount,note) VALUES(?,?,?,?,?)",(session["user_id"],kind,category,amount,note))
        flash("Transaction saved.","success")
    except (ValueError,TypeError): flash("Enter a valid transaction.","error")
    return redirect(url_for("dashboard")+"#money")

@app.route("/transactions/delete/<int:txn_id>",methods=["POST"])
@login_required
def delete_transaction(txn_id):
    with db() as con: con.execute("DELETE FROM transactions WHERE id=? AND user_id=?",(txn_id,session["user_id"]))
    return redirect(url_for("dashboard")+"#money")

@app.route("/goals/add",methods=["POST"])
@login_required
def add_goal():
    try:
        name=request.form.get("name","").strip(); target=float(request.form.get("target",0)); saved=float(request.form.get("saved",0)); date=request.form.get("target_date","")
        if not name or target<=0 or saved<0: raise ValueError()
        with db() as con: con.execute("INSERT INTO goals(user_id,name,target,saved,target_date) VALUES(?,?,?,?,?)",(session["user_id"],name,target,saved,date))
        flash("Goal saved.","success")
    except (ValueError,TypeError): flash("Enter valid goal details.","error")
    return redirect(url_for("dashboard")+"#goals")

@app.route("/goals/delete/<int:goal_id>",methods=["POST"])
@login_required
def delete_goal(goal_id):
    with db() as con: con.execute("DELETE FROM goals WHERE id=? AND user_id=?",(goal_id,session["user_id"]))
    return redirect(url_for("dashboard")+"#goals")

@app.route("/simulator/add",methods=["POST"])
@login_required
def add_sim_trade():
    try:
        asset=request.form.get("asset","").strip(); amount=float(request.form.get("amount",0))
        if not asset or amount<=0: raise ValueError()
        with db() as con: con.execute("INSERT INTO sim_trades(user_id,asset,amount) VALUES(?,?,?)",(session["user_id"],asset,amount))
        flash("Hypothetical practice entry saved. No real trade was made.","success")
    except (ValueError,TypeError): flash("Enter a valid simulated entry.","error")
    return redirect(url_for("dashboard")+"#simulator")

@app.route("/api/assistant",methods=["POST"])
@login_required
def assistant():
    q=request.get_json(force=True).get("message","").strip()
    if not q: return jsonify({"answer":"Ask a question to get started."})
    return jsonify({"answer":financial_answer(q)})

def financial_answer(question):
    q=question.lower()
    if any(x in q for x in ["otp","upi pin","guaranteed return","double money","send money first","secret tip","risk free"]):
        return ("⚠️ Potential warning signs: guaranteed or unusually high returns, urgency, secrecy, requests for OTP/UPI PIN/passwords, "
        "or payments to personal accounts. Do not share credentials or transfer money under pressure. Independently verify the entity "
        "using official regulator or institution channels. This is a warning checklist, not a definitive fraud verdict.")
    if any(x in q for x in ["crypto","bitcoin","ethereum"]):
        return ("CRYPTOCURRENCY — beginner overview\\nPotential benefits: open networks, programmable transfers and exposure to an emerging technology.\\n"
        "Risks: extreme price volatility, scams, custody/key loss, platform failure, liquidity issues and changing regulation/tax treatment. "
        "There is no guaranteed return and a token can lose most or all of its value. Learn how custody, fees and risks work before forming an opinion. "
        "This prototype has no live crypto prices and does not recommend buying or selling.")
    if any(x in q for x in ["stock","share","equity","nifty","sensex"]):
        return ("STOCKS — beginner overview\\nPotential benefits: ownership in a business and possible long-term capital appreciation/dividends.\\n"
        "Risks: prices can fall, individual companies can fail, valuations can be excessive and returns are uncertain. Diversification, fees, "
        "time horizon and the possibility of loss matter. Market movements are not reliably predictable. No live quotes are connected here.")
    if any(x in q for x in ["mutual fund","sip","etf","index fund"]):
        return ("FUNDS — beginner overview\\nMutual funds pool investor money; ETFs trade on exchanges; index funds aim to track an index. SIP is a way to contribute periodically, "
        "not a product or a guarantee. Compare the underlying assets, expense ratio, tracking error, exit load, liquidity, tax treatment and risk level. "
        "Market-linked funds can lose value.")
    if any(x in q for x in ["fd","fixed deposit","bond","debt fund"]):
        return ("FIXED INCOME — beginner overview\\nFixed deposits offer stated interest terms subject to issuer/bank conditions and applicable deposit protection limits. "
        "Bonds involve issuer credit risk, interest-rate risk and liquidity risk. Compare effective yield, tenure, premature withdrawal terms, fees, taxation and issuer quality.")
    if any(x in q for x in ["gold","real estate","property"]):
        return ("GOLD / REAL ESTATE — beginner overview\\nGold may diversify some portfolios but prices fluctuate and it produces no regular income in its physical form; storage and spread costs matter. "
        "Real estate can be illiquid and involves legal-title, maintenance, vacancy, leverage and transaction costs. Neither is risk-free.")
    if any(x in q for x in ["loan","emi","borrow","interest rate"]):
        return ("LOAN CHECKLIST\\nCompare the annual percentage cost, reducing-balance rate, processing fees, insurance, late charges, prepayment rules and total repayment. "
        "Review the lender's Key Facts Statement. Check EMI against take-home income after essentials, existing obligations and a savings buffer. "
        "Eligibility is not the same as affordability.")
    if any(x in q for x in ["budget","expense","income","save","emergency fund"]):
        return ("BUDGETING\\nList take-home income, essential costs, flexible spending, debt payments and irregular annual expenses. Set a realistic savings goal and build an emergency buffer gradually. "
        "A positive monthly remainder is not automatically available for investment.")
    if any(x in q for x in ["compare","pros and cons","difference"]):
        return ("To compare investment types, examine: risk of loss, expected variability (not promised return), liquidity, fees, taxes, time horizon, complexity, regulation and diversification. "
        "Tell me which two categories you want to understand, such as FD vs debt fund or index fund vs individual stocks.")
    return ("I can explain stocks, mutual funds, ETFs, SIPs, FDs, bonds, gold, real estate, crypto, loans, budgeting and common scams in beginner-friendly language. "
    "Ask about a specific topic or compare two options. This prototype uses a built-in educational rules engine, not a connected generative AI or live market feed. "
    "Do not share PAN, Aadhaar, bank details, passwords, OTPs or UPI PINs.")

@app.route("/api/emi",methods=["POST"])
def api_emi():
    data=request.get_json(force=True)
    try:
        p=float(data["principal"]); rate=float(data["rate"]); months=int(data["months"])
        if p<=0: raise ValueError()
        emi=calculate_emi(p,rate,months)
        return jsonify({"emi":round(emi,2),"total":round(emi*months,2),"interest":round(emi*months-p,2)})
    except Exception: return jsonify({"error":"Enter a positive principal, non-negative rate and positive tenure."}),400

@app.route("/health")
def health(): return jsonify({"status":"ok","app":"FinGuard AI"})
init_db()
if __name__=="__main__": app.run(host="0.0.0.0",port=int(os.environ.get("PORT",5000)),debug=False)
