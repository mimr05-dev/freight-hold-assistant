"""
This is the list of causes that can hold or delay a shipment, who pays for each (POL-01 section 3)
and which procedure applies.
"""

#CONSTANT CONFIG
CAUSES = {
    # code: label, direction, paid_by, party, procedure, customer_wording
    "HS_QUERY": ("Customs query on HS classification", "IMPORT", "Consignee", "consignee", "SOP-IMP-01",
                 "Customs has queried the tariff (HS) classification of the goods"),
    "VALUATION_QUERY": ("Customs query on declared value", "IMPORT", "Consignee", "consignee", "SOP-IMP-02",
                        "Customs has queried the declared value and asked for proof of payment"),
    "CUSTOMS_EXAM": ("Customs physical examination", "IMPORT", "Consignee; waiver may be requested", "consignee",
                     "SOP-IMP-03", "Customs selected the container for physical examination"),
    "IMPORT_PERMIT": ("Import permit or agency approval pending", "IMPORT", "Consignee", "consignee", "SOP-IMP-04",
                      "The import permit or agency approval has not been issued yet"),
    "DUTY_UNPAID": ("Duty and tax payment pending", "IMPORT", "Consignee", "consignee", "SOP-IMP-05",
                    "Import duty and tax have not been paid yet, so Customs cannot release"),
    "DO_HOLD_FREIGHT": ("Delivery order held: freight unpaid by shipper", "IMPORT",
                        "Billed to consignee; recoverable from shipper", "shipper", "SOP-IMP-06",
                        "The shipping line is holding the delivery order because the freight has not been paid at origin"),
    "DOC_MISMATCH": ("Document mismatch, amendment needed", "IMPORT",
                     "Billed to consignee; recoverable from shipper", "shipper", "SOP-IMP-07",
                     "The bill of lading does not agree with the invoice or packing list and must be amended"),
    "VESSEL_DELAY": ("Vessel delay", "BOTH", "No D&D (free time starts at discharge)", "carrier", "SOP-IMP-08",
                     "The vessel arrived later than planned"),
    "CONGESTION": ("Port congestion", "IMPORT", "Claim from carrier or terminal", "terminal", "SOP-IMP-08",
                   "The terminal is congested and gate slots were not available"),
    "CONSIGNEE_NOT_READY": ("Consignee not ready to receive", "IMPORT", "Consignee", "consignee", "SOP-IMP-09",
                            "Your warehouse asked us to hold the container until it could receive it"),
    "HAULIER_SHORTAGE": ("Haulier shortage", "IMPORT", "Company, with supervisor approval", "company", "SOP-IMP-09",
                         "No trailer was available to collect the container after release"),
    "LATE_DOCS": ("Missed cut-off: late documents", "EXPORT", "Exporter", "shipper", "SOP-EXP-01",
                  "The shipping documents reached us after the vessel cut-off"),
    "VGM_MISSING": ("Missed cut-off: VGM not filed", "EXPORT", "Exporter", "shipper", "SOP-EXP-01",
                    "The verified gross mass (VGM) was not filed before the cut-off"),
    "K2_QUERY": ("K2 export declaration query", "EXPORT", "Exporter", "shipper", "SOP-EXP-02",
                 "Customs queried the export declaration (K2)"),
    "EXPORT_PERMIT": ("Export permit or licence pending", "EXPORT", "Exporter", "shipper", "SOP-EXP-02",
                      "The export licence or certificate has not been issued yet"),
    "ROLLED": ("Cargo rolled by carrier", "EXPORT", "Claim from carrier", "carrier", "SOP-EXP-03",
               "The carrier rolled the cargo to a later vessel"),
    "EMPTY_SHORTAGE": ("Empty container shortage", "EXPORT", "Claim from carrier", "carrier", "SOP-EXP-03",
                       "The depot had no empty containers to release"),
}

MALAY_WORDING = {
    "HS_QUERY": "Kastam mempersoalkan kod tarif (HS) barangan", "VALUATION_QUERY": "Kastam mempersoalkan nilai yang diisytiharkan dan meminta bukti pembayaran",
    "CUSTOMS_EXAM": "Kastam memilih kontena untuk pemeriksaan fizikal", "IMPORT_PERMIT": "Permit import atau kelulusan agensi belum dikeluarkan",
    "DUTY_UNPAID": "Duti dan cukai import belum dibayar, jadi Kastam belum boleh melepaskan kontena",
    "DO_HOLD_FREIGHT": "Syarikat perkapalan menahan delivery order kerana tambang belum dibayar di negara asal",
    "DOC_MISMATCH": "Bill of lading tidak sepadan dengan invois atau packing list dan perlu dipinda",
    "VESSEL_DELAY": "Kapal tiba lewat daripada jadual", "CONGESTION": "Terminal sesak dan slot pintu tidak tersedia",
    "CONSIGNEE_NOT_READY": "Gudang anda meminta kami menahan kontena sehingga boleh menerima",
    "HAULIER_SHORTAGE": "Tiada treler untuk mengambil kontena selepas pelepasan",
    "LATE_DOCS": "Dokumen penghantaran sampai selepas cut-off kapal", "VGM_MISSING": "VGM tidak difailkan sebelum cut-off",
    "K2_QUERY": "Kastam mempersoalkan borang eksport K2", "EXPORT_PERMIT": "Lesen atau sijil eksport belum dikeluarkan",
    "ROLLED": "Syarikat perkapalan memindahkan kargo ke kapal seterusnya", "EMPTY_SHORTAGE": "Depoh tiada kontena kosong",
}

# For D&D: which causes stop the clock in the customer's favour or not. Vessel delay never creates D&D.
NO_DND = {"VESSEL_DELAY"}

HOLD_KINDS = set(CAUSES)


def label(code:str):
    return CAUSES[code][0] if code in CAUSES else code


def paid_by(code:str):
    return CAUSES[code][2] if code in CAUSES else "Not determined"


def party(code:str):
    return CAUSES[code][3] if code in CAUSES else "unknown"


def procedure(code:str):
    return CAUSES[code][4] if code in CAUSES else None


def customer_wording(code:str):
    return CAUSES[code][5] if code in CAUSES else ""


# Tracker remarks (English and Malay) mapped to a cause. Vague remarks map to None on purpose.
REMARK_RULES = [
    (r"valuation|value low|minta dokumen bayar|po \+ tt|proof", "VALUATION_QUERY"),
    (r"\(hs\)|hs code|tariff code|classification", "HS_QUERY"),
    (r"ce selected|examination|\bexam\b|pemeriksaan|periksa", "CUSTOMS_EXAM"),
    (r"duty|sst|cukai", "DUTY_UNPAID"),
    (r"d/o belum|frt origin|freight unpaid|tak bayar|telex", "DO_HOLD_FREIGHT"),
    (r"mismatch|amend|bl vs inv|tak sama", "DOC_MISMATCH"),
    (r"vessel late|new eta|kapal lewat|vessel delay", "VESSEL_DELAY"),
    (r"congest|sesak|gate slot|yard full|yard penuh", "CONGESTION"),
    (r"no trailer|trailer|lori|haulier|driver", "HAULIER_SHORTAGE"),
    (r"gudang|warehouse", "CONSIGNEE_NOT_READY"),
    (r"\bvgm\b", "VGM_MISSING"),
    (r"rolled|next vsl|roll", "ROLLED"),
    (r"no empty|kosong|empty short", "EMPTY_SHORTAGE"),
    (r"docs? late|dokumen lewat|lambat hantar|after cut-?off", "LATE_DOCS"),
    (r"k2 query|k2 queried", "K2_QUERY"),
    (r"permit|lesen|licen[cs]e|oga|approval pending|agency", "PERMIT"),
]
VAGUE_REMARKS = r"^(delay - pls chase|follow up|pending|status\?|waiting|on hold|check w/ customs|ok|closed|tunggu|pending payment)$"
