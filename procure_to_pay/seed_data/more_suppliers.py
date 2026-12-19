"""more_suppliers.py - eight more (invented) suppliers that Acme Manufacturing buys from, and their price lists.

Together with the seven in company_data.py they make fifteen suppliers in the trades a Pune engineering
plant buys from: fasteners, packaging, electricals, safety gear, lubricants and chemicals, office
supplies and cutting tools. Every name, person, phone number, bank account and tax number is fictional.
SUP-008 is kept for the supplier still waiting for approval (Konkan Fasteners).
"""

EXTRA_SUPPLIERS = [
    {
        "id": "SUP-009", "name": "Saurashtra Fastenings Pvt Ltd", "pan": "AAICS7315H", "state_code": "24",
        "address": "Plot 88, GIDC Phase II, Shapar-Veraval, Rajkot 360024, Gujarat",
        "contact_name": "Hiren Vaghela", "contact_phone": "+91 98250 47361",
        "contact_email": "hiren.vaghela@saurashtrafastenings.example",
        "bank_name": "Bank of Baroda, Shapar", "bank_account_number": "29870200004417", "bank_ifsc": "BARB0SHAPAR",
        "payment_terms_days": 45, "contract_document": "contract-saurashtra-fastenings.pdf", "status": "active",
    },
    {
        "id": "SUP-010", "name": "Shivneri Corrugated Boxes LLP", "pan": "ACJFS2087N", "state_code": "27",
        "address": "Gat 1187, Kurali-Alandi Road, Chakan, Pune 410501, Maharashtra",
        "contact_name": "Prakash Gaikwad", "contact_phone": "+91 97644 20518",
        "contact_email": "prakash.gaikwad@shivneriboxes.example",
        "bank_name": "Cosmos Co-operative Bank, Chakan", "bank_account_number": "098100106233", "bank_ifsc": "COSB0000098",
        "payment_terms_days": 30, "contract_document": "contract-shivneri-boxes.pdf", "status": "active",
    },
    {
        "id": "SUP-011", "name": "Kaveri Switchgear Pvt Ltd", "pan": "AAFCK6642B", "state_code": "33",
        "address": "SF 214, SIDCO Industrial Estate, Kurichi, Coimbatore 641021, Tamil Nadu",
        "contact_name": "Lakshmi Narayanan", "contact_phone": "+91 94430 81266",
        "contact_email": "lakshmi.n@kaveriswitchgear.example",
        "bank_name": "Canara Bank, Kurichi", "bank_account_number": "1206201004589", "bank_ifsc": "CNRB0001206",
        "payment_terms_days": 60, "contract_document": "contract-kaveri-switchgear.pdf", "status": "active",
    },
    {
        "id": "SUP-012", "name": "Nashik Cables & Conductors Pvt Ltd", "pan": "AAECN3921R", "state_code": "27",
        "address": "F-41, MIDC Ambad, Nashik 422010, Maharashtra",
        "contact_name": "Manoj Pawar", "contact_phone": "+91 98901 63472",
        "contact_email": "manoj.pawar@nashikcables.example",
        "bank_name": "Union Bank of India, Ambad", "bank_account_number": "546101010038812", "bank_ifsc": "UBIN0554618",
        "payment_terms_days": 45, "contract_document": "contract-nashik-cables.pdf", "status": "active",
    },
    {
        "id": "SUP-013", "name": "Rakshak Safety Products", "pan": "AAOFR5508K", "state_code": "24",
        "address": "Shed C-17, GIDC Industrial Estate, Vapi 396195, Gujarat",
        "contact_name": "Jignesh Patel", "contact_phone": "+91 99099 35184",
        "contact_email": "jignesh.patel@rakshaksafety.example",
        "bank_name": "HDFC Bank, Vapi GIDC", "bank_account_number": "50200061873390", "bank_ifsc": "HDFC0001946",
        "payment_terms_days": 30, "contract_document": "contract-rakshak-safety.pdf", "status": "active",
    },
    {
        "id": "SUP-014", "name": "Ganga Industrial Chemicals Pvt Ltd", "pan": "AAGCG8834F", "state_code": "09",
        "address": "C-9, Panki Industrial Area, Site II, Kanpur 208022, Uttar Pradesh",
        "contact_name": "Alok Srivastava", "contact_phone": "+91 94150 72639",
        "contact_email": "alok.srivastava@gangachem.example",
        "bank_name": "Punjab National Bank, Panki", "bank_account_number": "4467002100019284", "bank_ifsc": "PUNB0446700",
        "payment_terms_days": 30, "contract_document": "contract-ganga-chemicals.pdf", "status": "blocked",
        "status_reason": "Blocked on 3 Dec 2026: the supplier's GSTIN shows as suspended on the GST portal for "
                         "returns not filed since September. No new orders or payments until it is restored "
                         "(ap-policy.pdf §AP-7.8).",
    },
    {
        "id": "SUP-015", "name": "Ambala Hardware Industries", "pan": "AAQFA1176D", "state_code": "06",
        "address": "Plot 312, Industrial Growth Centre, Saha, Ambala 133104, Haryana",
        "contact_name": "Gurpreet Sandhu", "contact_phone": "+91 98120 54087",
        "contact_email": "gurpreet.sandhu@ambalahardware.example",
        "bank_name": "Punjab & Sind Bank, Saha", "bank_account_number": "07311100002563", "bank_ifsc": "PSIB0000731",
        "payment_terms_days": 45, "contract_document": "contract-ambala-hardware.pdf", "status": "active",
    },
    {
        "id": "SUP-016", "name": "Vidarbha Lubricants Pvt Ltd", "pan": "AAFCV4417J", "state_code": "27",
        "address": "Plot B-62, MIDC Hingna, Nagpur 440016, Maharashtra",
        "contact_name": "Snehal Deshmukh", "contact_phone": "+91 97300 18825",
        "contact_email": "snehal.deshmukh@vidarbhalube.example",
        "bank_name": "Bank of Maharashtra, Hingna", "bank_account_number": "60258841107", "bank_ifsc": "MAHB0001537",
        "payment_terms_days": 30, "contract_document": "contract-vidarbha-lubricants.pdf", "status": "active",
    },
]

# item_code: (description, unit of measure, HSN code, GST rate %, agreed unit price in INR)
EXTRA_CATALOGUE = {
    "SUP-009": {
        "BLT-M10-100": ("Steel hex bolts M10 x 40, box of 100", "box", "7318", "18", "1640.00"),
        "BLT-M12-50": ("Steel hex bolts M12 x 50, box of 50", "box", "7318", "18", "1525.00"),
        "NUT-M10-100": ("Hex nuts M10, box of 100", "box", "7318", "18", "560.00"),
        "NUT-NYL-M8": ("Nylock nuts M8, box of 100", "box", "7318", "18", "690.00"),
        "SCR-SS-M6": ("Socket head cap screws SS M6 x 20, box of 100", "box", "7318", "18", "1380.00"),
        "WSH-SPR-M10": ("Spring washers M10, pack of 500", "pack", "7318", "18", "740.00"),
        "ANC-M12-25": ("Anchor fasteners M12, box of 25", "box", "7318", "18", "1175.00"),
        "STD-M16-1M": ("Threaded rod M16, 1 metre", "piece", "7318", "18", "215.00"),
    },
    "SUP-010": {
        "BOX-3PLY-S": ("3-ply corrugated box 300x200x150 mm", "piece", "4819", "18", "24.50"),
        "BOX-5PLY-M": ("5-ply corrugated box 450x350x300 mm", "piece", "4819", "18", "58.00"),
        "BOX-5PLY-L": ("5-ply corrugated box 600x400x400 mm", "piece", "4819", "18", "86.50"),
        "BOX-7PLY-XL": ("7-ply export box 800x600x500 mm", "piece", "4819", "18", "164.00"),
        "SHT-CRG-3P": ("Corrugated sheet 3-ply, 1200x1000 mm", "piece", "4808", "18", "31.00"),
        "PTN-CRG-24": ("Corrugated partition set, 24 cells", "set", "4819", "18", "42.00"),
        "ROL-CRG-2F": ("Corrugated roll 2-ply, 1 m x 50 m", "roll", "4808", "18", "1280.00"),
    },
    "SUP-011": {
        "MCB-SP-16A": ("MCB single pole 16 A, C curve", "piece", "8536", "18", "182.00"),
        "MCB-TP-32A": ("MCB triple pole 32 A, C curve", "piece", "8536", "18", "945.00"),
        "RCCB-4P-63": ("RCCB 4 pole 63 A, 30 mA", "piece", "8536", "18", "2860.00"),
        "CTR-3P-25A": ("Power contactor 3 pole 25 A, 230 V coil", "piece", "8536", "18", "1420.00"),
        "OLR-14-23A": ("Thermal overload relay 14-23 A", "piece", "8536", "18", "1135.00"),
        "PB-STN-2": ("Push button station, start/stop", "piece", "8536", "18", "365.00"),
        "DB-8WAY-TPN": ("Distribution board 8-way TPN, double door", "piece", "8537", "18", "3480.00"),
        "IND-LMP-22": ("LED indicator lamp 22 mm, red", "piece", "8531", "18", "68.00"),
    },
    "SUP-012": {
        "CBL-1.5-90": ("PVC insulated copper wire 1.5 sq mm, 90 m coil", "coil", "8544", "18", "1390.00"),
        "CBL-2.5-90": ("PVC insulated copper wire 2.5 sq mm, 90 m coil", "coil", "8544", "18", "2210.00"),
        "CBL-4C-2.5": ("Armoured cable 4 core 2.5 sq mm, per metre", "metre", "8544", "18", "148.00"),
        "CBL-3C-1.5F": ("Flexible cable 3 core 1.5 sq mm, 100 m coil", "coil", "8544", "18", "3650.00"),
        "CBL-CTL-12C": ("Control cable 12 core 0.75 sq mm, per metre", "metre", "8544", "18", "96.00"),
        "LUG-CU-25": ("Copper cable lugs 25 sq mm, pack of 50", "pack", "8536", "18", "620.00"),
        "GLD-PG16-50": ("Cable glands PG16 brass, pack of 50", "pack", "8547", "18", "1450.00"),
    },
    "SUP-013": {
        "HLM-IND-YEL": ("Industrial safety helmet, yellow, ratchet", "piece", "6506", "18", "275.00"),
        "SHO-STL-09": ("Safety shoes, steel toe, size 9", "pair", "6403", "18", "1120.00"),
        "SHO-STL-10": ("Safety shoes, steel toe, size 10", "pair", "6403", "18", "1120.00"),
        "GLV-LTH-L": ("Leather welding gloves, size L", "pair", "4203", "12", "235.00"),
        "MSK-FFP2-50": ("FFP2 dust masks, box of 50", "box", "6307", "5", "1250.00"),
        "APR-PVC-L": ("PVC chemical apron, large", "piece", "3926", "18", "310.00"),
        "HRN-FB-01": ("Full-body safety harness, double lanyard", "piece", "6307", "12", "2450.00"),
        "SHL-FACE-01": ("Face shield with headgear", "piece", "3926", "18", "395.00"),
    },
    "SUP-014": {
        "DEG-SOL-20L": ("Solvent degreaser, 20 L can", "can", "3814", "18", "3180.00"),
        "RST-PRV-5L": ("Rust preventive oil, 5 L can", "can", "3403", "18", "1240.00"),
        "CLN-ALK-25KG": ("Alkaline parts cleaner, 25 kg drum", "drum", "3402", "18", "2760.00"),
        "PHS-ZN-35KG": ("Zinc phosphating chemical, 35 kg carboy", "carboy", "3824", "18", "5890.00"),
        "IPA-99-20L": ("Isopropyl alcohol 99%, 20 L can", "can", "2905", "18", "3420.00"),
        "THN-NC-20L": ("NC thinner, 20 L can", "can", "3814", "18", "2140.00"),
    },
    "SUP-015": {
        "HNG-SS-100": ("Stainless steel butt hinge 100 mm", "piece", "8302", "18", "118.00"),
        "HDL-PUL-150": ("Cabinet pull handle 150 mm, zinc", "piece", "8302", "18", "86.00"),
        "CST-75-SW": ("Swivel castor wheel 75 mm, with brake", "piece", "8302", "18", "240.00"),
        "LCK-CAM-20": ("Cam lock 20 mm, keyed alike", "piece", "8301", "18", "92.00"),
        "RVT-AL-4": ("Aluminium blind rivets 4 mm, box of 500", "box", "7616", "18", "640.00"),
        "CLP-HSE-32": ("Hose clamps 32 mm, pack of 50", "pack", "7326", "18", "580.00"),
        "CHN-6MM-1M": ("Galvanised chain 6 mm, per metre", "metre", "7315", "18", "145.00"),
        "SHK-BW-10": ("Bow shackle 10 mm, galvanised", "piece", "7326", "18", "128.00"),
    },
    "SUP-016": {
        "GRB-OIL-220-20L": ("Gear oil ISO VG 220, 20 L can", "can", "2710", "18", "3890.00"),
        "SPN-OIL-10-20L": ("Spindle oil ISO VG 10, 20 L can", "can", "2710", "18", "2960.00"),
        "SLW-OIL-68-20L": ("Slideway oil ISO VG 68, 20 L can", "can", "2710", "18", "3340.00"),
        "CMP-OIL-100-20L": ("Compressor oil ISO VG 100, 20 L can", "can", "2710", "18", "3720.00"),
        "GRS-MOS-2KG": ("Moly grease, 2 kg tin", "tin", "3403", "18", "865.00"),
        "CUT-OIL-NS-20L": ("Neat cutting oil, 20 L can", "can", "2710", "18", "3260.00"),
        "HYD-OIL-46-210L": ("Hydraulic oil ISO VG 46, 210 L barrel", "barrel", "2710", "18", "31800.00"),
    },
}
