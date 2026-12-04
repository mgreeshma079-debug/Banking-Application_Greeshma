#!/usr/bin/env python3
"""Generate the fictional Brightwater Bank policy documents used for RAG (PDF, DOCX, TXT).

Run in a throwaway container so nothing needs installing locally:
  docker run --rm -v "$PWD":/work -w /work python:3.12-slim \
    sh -c "pip install -q fpdf2==2.8.1 python-docx==1.1.2 && python scripts/generate_sample_docs.py"
All content is fictional and written for this assessment.
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK
from fpdf import FPDF

OUT = Path(__file__).resolve().parents[1] / "sample-docs"
BANK = "Brightwater Bank"

DOCS: dict[str, list[tuple[str, list[str]]]] = {
    "savings-account-terms.pdf": [
        ("1. Savings Account - Overview and Eligibility", [
            f"These terms apply to all Regular and Premium Savings Accounts offered by {BANK}. They should be read with the Fees and Charges Schedule.",
            "Eligibility: resident individuals aged 18 years or above may open a savings account in their own name. Minors aged 10 years or above may open an account operated jointly with a parent or legal guardian.",
            "Joint accounts may have up to four (4) holders, operated as 'Either or Survivor', 'Former or Survivor' or 'Jointly'.",
            "Account opening requires completed KYC: an officially valid identity and address document (Aadhaar, passport, voter ID or driving licence) and a PAN card. Customers without a PAN must submit Form 60.",
        ]),
        ("2. Minimum Balance Requirements", [
            "Savings accounts must maintain a Monthly Average Balance (MAB), calculated as the sum of each day's closing balance divided by the number of days in the month.",
            "Required MAB by branch location: Metro and Urban branches - INR 10,000; Semi-urban branches - INR 5,000; Rural branches - INR 2,500.",
            "Premium Savings Accounts require an MAB of INR 25,000 at all locations.",
            "Non-maintenance charge: if the MAB falls short, a charge of 6% of the shortfall is levied, capped at INR 500 per month, plus GST. The charge never makes the account balance negative.",
            "Basic Savings Bank Deposit Accounts (BSBDA) are zero-balance accounts and carry no minimum balance requirement or non-maintenance charge.",
        ]),
        ("3. Interest on Savings Balances", [
            "Interest is calculated on the daily closing balance and credited quarterly, at the end of March, June, September and December.",
            "Current savings interest rates (per annum): balances up to INR 1 lakh - 3.00%; balances above INR 1 lakh and up to INR 10 lakh - 3.50%; balances above INR 10 lakh - 4.00%.",
            "Rates are reviewed by the bank's Asset Liability Committee and any change is notified on the website and in branches at least 30 days in advance.",
        ]),
        ("4. Inactive Accounts, Nomination and Closure", [
            "An account with no customer-induced transaction for 24 months is classified as inoperative. It can be reactivated free of charge by submitting updated KYC at any branch.",
            "Balances unclaimed for 10 years are transferred to the regulator's Depositor Education and Awareness Fund; the customer can still claim them at any time.",
            "Nomination is available for all individual accounts and is strongly recommended.",
            "Account closure charges: closure within 14 days of opening - free; closure after 14 days but within 12 months - INR 500; closure after 12 months - free.",
        ]),
    ],
    "fees-and-charges-schedule.pdf": [
        ("1. Debit Cards and ATM Usage", [
            f"This schedule lists the standard service charges of {BANK} for retail customers. All charges are exclusive of GST at 18% unless stated otherwise.",
            "Debit card annual fee: Classic card INR 199; Platinum card INR 499. The first year is free for Premium Savings customers.",
            "Card replacement (lost, stolen or damaged): INR 250. PIN regeneration: INR 50.",
            "ATM transactions: 5 free transactions per month at Brightwater ATMs. At other banks' ATMs: 3 free transactions per month in metro locations and 5 in non-metro locations. Beyond the free limit: INR 23 per financial transaction and INR 10 per non-financial transaction (such as balance enquiry).",
        ]),
        ("2. International and Foreign Currency Transactions", [
            "Overseas card transactions: a foreign currency mark-up of 3.5% of the transaction value applies to all purchases made in a foreign currency or with an overseas merchant, including online purchases. GST at 18% is charged on the mark-up amount.",
            "International ATM cash withdrawal: INR 150 per withdrawal plus the 3.5% foreign currency mark-up.",
            "International ATM balance enquiry: INR 25 per enquiry.",
            "Cards must be enabled for international use in the mobile app before travelling; international usage is disabled by default.",
        ]),
        ("3. Fund Transfers, Cheques and Other Services", [
            "NEFT and RTGS through internet or mobile banking: free. NEFT at a branch: INR 2 (up to INR 10,000), INR 4 (INR 10,001 to 1 lakh), INR 14 (1 lakh to 2 lakh), INR 24 (above 2 lakh).",
            "IMPS: up to INR 1,000 - free; INR 1,001 to INR 1 lakh - INR 5 per transfer; above INR 1 lakh - INR 15 per transfer. UPI transfers are free.",
            "Cheque book: 25 cheque leaves free per financial year, then INR 4 per leaf.",
            "Cheque returned unpaid for insufficient funds: INR 500 per instance. Stop-payment instruction: INR 100 per cheque.",
            "SMS alerts: INR 15 per quarter. Duplicate account statement: INR 100 per statement. Balance certificate: INR 100.",
        ]),
    ],
    "loan-eligibility-policy.pdf": [
        ("1. Personal Loan - Eligibility Criteria", [
            f"This policy sets out who is eligible for an unsecured Personal Loan from {BANK} and what documents are required. Final approval is subject to credit assessment.",
            "Age: salaried applicants 21 to 60 years; self-employed applicants 25 to 65 years (age at loan maturity).",
            "Minimum net monthly income: INR 25,000 for salaried applicants (INR 30,000 for applicants living in metro cities). Self-employed applicants need a minimum annual income of INR 4 lakh as per their latest ITR.",
            "Employment stability: salaried applicants need at least 1 year of total work experience with at least 6 months with the current employer. Self-employed applicants need a business vintage of at least 3 years.",
            "Credit score: a bureau credit score of 700 or above is required. Applicants with no credit history are assessed case by case.",
            "Fixed Obligation to Income Ratio (FOIR): total EMIs including the new loan must not exceed 50% of net monthly income.",
        ]),
        ("2. Loan Amount, Tenure, Interest and Charges", [
            "Loan amount: INR 50,000 to INR 25 lakh. Tenure: 12 to 60 months.",
            "Interest rate: 10.75% to 18.00% per annum (fixed), depending on the applicant's credit profile, income and employer category.",
            "Processing fee: up to 2% of the loan amount, subject to a minimum of INR 1,999, plus GST.",
            "Prepayment: part-prepayment is allowed after 6 EMIs have been paid. Foreclosure charge: 4% of the principal outstanding.",
            "Late EMI payment: penal charge of 2% per month on the overdue EMI amount.",
        ]),
        ("3. Documents Required and Processing Time", [
            "Identity proof: Aadhaar, passport, voter ID or driving licence. PAN card is mandatory for all applicants.",
            "Address proof: Aadhaar, passport, utility bill (not older than 2 months) or registered rent agreement.",
            "Income proof for salaried applicants: salary slips for the last 3 months, bank statements for the last 6 months showing salary credits, and Form 16 for the last 2 years.",
            "Income proof for self-employed applicants: Income Tax Returns for the last 2 years with computation of income, business proof (GST registration or shop establishment certificate) and bank statements for the last 12 months.",
            "Two recent passport-size photographs.",
            "Processing time: a credit decision is communicated within 3 working days of receiving a complete application. Approved loans are disbursed within 48 hours of signing the loan agreement.",
        ]),
    ],
    "privacy-policy.pdf": [
        ("1. Information We Collect", [
            f"{BANK} is committed to protecting the personal data of its customers. This policy explains what we collect, why, and the choices you have.",
            "We collect: identity and KYC information (name, date of birth, Aadhaar, PAN, photographs); contact details (address, phone number, email); financial and transaction information; and device and usage information when you use our digital channels (device ID, IP address, app version).",
            "We collect information directly from you, from your use of our services, and from credit bureaus and government databases for verification.",
        ]),
        ("2. How We Use and Share Information", [
            "We use personal data to open and operate accounts, verify identity, process transactions, prevent fraud, meet legal and regulatory obligations, and, with your consent, to tell you about relevant products.",
            "We share data only with: credit information companies; regulators, law-enforcement and tax authorities where required by law; and service providers who process data on our behalf under written contracts with confidentiality obligations.",
            "We never sell customers' personal data.",
            "Marketing: we send marketing messages only with your consent. You can opt out at any time in the mobile app under Settings > Privacy, or by emailing privacy@brightwater.example. Opt-out requests are applied within 7 working days.",
        ]),
        ("3. Retention, Security and Your Rights", [
            "Account and transaction records are retained for 10 years after the end of the customer relationship, as required by anti-money-laundering rules. CCTV footage from branches and ATMs is retained for 90 days unless needed for an investigation.",
            "Security: data is encrypted in transit and at rest, access is role-based and logged, and staff receive annual data-protection training.",
            "Your rights: you may request access to, or correction of, your personal data. Requests are answered within 30 days.",
            "Grievances: contact the Data Protection Officer at dpo@brightwater.example. If you are not satisfied with the response within 30 days, you may escalate to the banking ombudsman.",
        ]),
    ],
}

DOCX_DOC = ("card-dispute-procedure.docx", [
    ("1. Scope of the Card Dispute Procedure", [
        f"This procedure explains how {BANK} customers can dispute debit card and credit card transactions.",
        "It covers: unauthorised or fraudulent transactions; duplicate charges; goods or services paid for but not received; incorrect amounts; and ATM withdrawals where cash was not dispensed but the account was debited.",
    ]),
    ("2. Time Limits and Customer Liability", [
        "Customers must raise a dispute within 30 days of the transaction date. Disputes raised after 30 days are accepted only at the bank's discretion.",
        "Unauthorised electronic transactions must be reported immediately. Customer liability depends on how quickly the bank is informed: reported within 3 working days - zero liability; reported within 4 to 7 working days - liability limited to the transaction value or INR 10,000, whichever is lower; reported after 7 working days - as decided under the bank's board-approved policy.",
        "ATM cash not dispensed: the amount is automatically reversed within 5 working days of the transaction (T+5). If the reversal is delayed beyond this, the bank pays compensation of INR 100 per day of delay.",
    ]),
    ("3. How to Raise a Dispute and What Happens Next", [
        "Step 1: block the card immediately using the mobile app or by calling the 24x7 helpline on 1800-000-4040 (toll free).",
        "Step 2: submit the dispute form in the app, at a branch, or by email to cards.disputes@brightwater.example, giving the transaction date, amount, merchant and the reason for the dispute.",
        "Step 3: for unauthorised electronic transactions, a provisional (shadow) credit of the disputed amount is given within 10 working days of the complaint.",
        "Step 4: the bank investigates and, where applicable, raises a chargeback with the card network. Disputes are resolved within 90 days, and the customer is informed of the outcome by SMS and email.",
    ]),
])

TXT_DOC = ("digital-banking-security-guidelines.txt", [
    ("Digital Banking Security Guidelines", [
        f"{BANK} will never ask for your OTP, PIN, CVV or internet banking password by phone, SMS or email. Never share these with anyone, including bank staff.",
        "Internet banking is locked for 24 hours after 3 consecutive failed login attempts. You can unlock it sooner by resetting your password with your debit card details.",
        "Daily limits: UPI transfers up to INR 1 lakh per day; IMPS and NEFT through mobile banking up to INR 5 lakh per day.",
    ]),
    ("Adding Beneficiaries and Reporting Fraud", [
        "After you add a new beneficiary there is a 4-hour cooling period before the first transfer. For the first 24 hours, transfers to the new beneficiary are limited to INR 50,000 in total.",
        "Report suspected fraud immediately on the 24x7 helpline 1800-000-4040 or through 'Report Fraud' in the mobile app. You can also report cyber fraud on the national cyber-crime helpline 1930.",
    ]),
])

DEMO_DOC = ("fixed-deposit-policy.pdf", [
    ("1. Fixed Deposits - Key Features", [
        f"{BANK} Fixed Deposits (FDs) let customers earn a guaranteed interest rate for a chosen period.",
        "Minimum deposit: INR 5,000. Tenure: 7 days to 10 years.",
        "Interest rates for deposits below INR 2 crore (per annum): 7 to 45 days - 3.50%; 46 to 179 days - 4.75%; 180 days to less than 1 year - 5.75%; 1 year to less than 2 years - 6.80%; 2 years to 5 years - 7.00%; above 5 years up to 10 years - 6.50%.",
        "Senior citizens (aged 60 years and above) receive an additional 0.50% per annum on all tenures.",
    ]),
    ("2. Premature Withdrawal, Loans and Renewal", [
        "Premature withdrawal is allowed. The interest paid is the rate applicable for the period the deposit actually remained with the bank, minus a penalty of 1%.",
        "Tax Saver Fixed Deposits have a lock-in period of 5 years and cannot be withdrawn early.",
        "Loan or overdraft against an FD: up to 90% of the deposit amount, at 1% above the FD interest rate.",
        "Auto-renewal: unless instructed otherwise, deposits are renewed on maturity for the same tenure at the rate prevailing on the renewal date.",
    ]),
])


class PolicyPDF(FPDF):
    def __init__(self, title: str):
        super().__init__(format="A4")
        self.doc_title = title
        self.set_auto_page_break(auto=True, margin=18)

    def header(self):
        self.set_font("Helvetica", "B", 10)
        self.set_text_color(11, 92, 173)
        self.cell(0, 8, f"{BANK} - {self.doc_title}", new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)
        self.ln(2)

    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", "I", 8)
        self.cell(0, 8, f"Fictional document for training purposes. Page {self.page_no()}", align="C")


def title_of(name: str) -> str:
    return name.rsplit(".", 1)[0].replace("-", " ").title()


def write_pdf(name: str, sections, folder: Path) -> None:
    pdf = PolicyPDF(title_of(name))
    for heading, paras in sections:  # one section per page => meaningful page citations
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 13)
        pdf.multi_cell(0, 8, heading, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 11)
        for p in paras:
            pdf.multi_cell(0, 6, p, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)
    pdf.output(str(folder / name))


def write_docx(name: str, sections, folder: Path) -> None:
    doc = Document()
    doc.add_heading(f"{BANK} - {title_of(name)}", level=0)
    for i, (heading, paras) in enumerate(sections):
        if i:
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        doc.add_heading(heading, level=1)
        for p in paras:
            doc.add_paragraph(p)
    doc.save(str(folder / name))


def write_txt(name: str, sections, folder: Path) -> None:
    pages = [f"{heading}\n\n" + "\n\n".join(paras) for heading, paras in sections]
    (folder / name).write_text(f"{BANK} - {title_of(name)}\n\n" + "\n\f".join(pages), encoding="utf-8")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    (OUT / "demo-upload").mkdir(exist_ok=True)
    for n, s in DOCS.items():
        write_pdf(n, s, OUT)
    write_docx(*DOCX_DOC, OUT)
    write_txt(*TXT_DOC, OUT)
    write_pdf(*DEMO_DOC, OUT / "demo-upload")
    print("generated:", sorted(p.name for p in OUT.rglob("*.*")))
