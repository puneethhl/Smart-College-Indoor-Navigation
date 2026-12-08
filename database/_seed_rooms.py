"""
database/_seed_rooms.py — Verified Campus Room Inventory Seeder
===============================================================
Defines `rooms_data` extracted from verified floor blueprints and provides
`seed_rooms(conn)` without executing database writes on module import.
"""
import os
import sqlite3

rooms_data = [
    (-2, "CSBS-L", "CSBS Lab", "Computer Science & Business Systems", "Laboratory", "room-csbs-lab", "CSBS Department Laboratory"),

    (-1, "Staff", "Staff Room", "General", "Faculty Office", "room-staff", "Basement Staff Room"),
    (-1, "M-002", "Room M-002", "General", "Classroom", "room-m002", "Classroom M-002"),
    (-1, "M-003", "Room M-003", "General", "Classroom", "room-m003", "Classroom M-003"),
    (-1, "HOD-CE", "HOD Room (CE)", "Civil Engineering", "Administrative Office", "room-hod-ce", "Head of Civil Engineering Department"),
    (-1, "M-008", "IS Lab (M-008)", "Information Science", "Laboratory", "room-islab", "Information Science Laboratory M-008"),
    (-1, "HOD-DS", "HOD Room (Data Science)", "Data Science", "Administrative Office", "room-hod-ds", "Head of Data Science Department"),

    (0, "COE-Mech", "Centre of Excellence (Mech)", "Mechanical Engineering", "Laboratory", "room-coe-mech", "Centre of Excellence (Mechanical Engineering)"),
    (0, "128", "Room 128", "General", "Classroom", "room-128", "Classroom 128"),
    (0, "Principal", "Principal Office", "Administration", "Administrative Office", "room-principal", "Principal Office"),
    (0, "Admin-Office", "Administrative Office", "Administration", "Administrative Office", "room-admin-office", "College Administrative Office"),
    (0, "132", "Room 132", "General", "Classroom", "room-132", "Classroom 132"),
    (0, "Somalocha", "Samalochana Sambagana", "Administration", "Faculty Office", "room-somalocha", "Samalochana Sambagana Office"),
    (0, "President", "President Office", "Administration", "Administrative Office", "room-president", "President Office"),
    (0, "110", "Account Section", "Administration", "Administrative Office", "room-110-east", "Account Section (Room 110 East Wing)"),
    (0, "111", "Admission/Scholorship Section", "Administration", "Administrative Office", "room-111", "Admission/Scholorship Section (Room 111 East Wing)"),
    (0, "114-SCADA", "Scada Lab (114)", "Electrical / Electronics", "Laboratory", "room-scada-lab", "SCADA Laboratory"),
    (0, "Humanities", "Department of Humanities", "Humanities", "Faculty Office", "room-humanities", "Department of Humanities (South-East Wing)"),
    (0, "114", "Room 114", "General", "Classroom", "room-114", "Classroom 114"),
    (0, "116", "Staff Room (116)", "General", "Faculty Office", "room-116-staff", "Staff Room 116"),
    (0, "117", "Room 117", "General", "Classroom", "room-117", "Classroom 117"),
    (0, "118", "Room 118", "General", "Classroom", "room-118", "Classroom 118"),
    (0, "121", "Room 121", "General", "Classroom", "room-121", "Classroom 121"),
    (0, "123", "Room 123", "General", "Classroom", "room-123", "Classroom 123"),
    (0, "Staff-W", "Staff Room West", "General", "Faculty Office", "room-staff-west", "Staff Room West Wing"),
    (0, "124", "Room 124", "General", "Classroom", "room-124", "Classroom 124"),
    (0, "HOD-W", "HOD Room", "General", "Faculty Office", "room-hod", "Head of Department West"),
    (0, "126", "Room 126", "General", "Classroom", "room-126", "Classroom 126"),
    (0, "127", "Room 127", "General", "Classroom", "room-127", "Classroom 127"),
    (0, "138", "Room 138", "General", "Classroom", "room-138", "Inner Corridor Room 138"),
    (0, "136", "Room 136", "General", "Classroom", "room-136", "Inner Corridor Room 136"),
    (0, "120", "Room 120", "General", "Classroom", "room-120", "Inner Corridor Room 120"),
    (0, "119", "Room 119", "General", "Classroom", "room-119", "Inner Corridor Room 119"),

    (1, "225", "Room 225", "Information Science", "Classroom", "room-225", "Information Science Room 225"),
    (1, "226", "Oasis Lab (226)", "Information Science", "Laboratory", "room-226", "Oasis Computing Laboratory"),
    (1, "227", "Project Lab (227)", "Information Science", "Laboratory", "room-227", "IS Project Laboratory"),
    (1, "228", "HOD Room (228)", "Information Science", "Administrative Office", "room-228", "Head of Information Science"),
    (1, "229", "Room 229", "Information Science", "Classroom", "room-229", "Classroom 229"),
    (1, "230", "Anveshana (230)", "Information Science", "Laboratory", "room-230", "Anveshana Innovation Lab"),
    (1, "224", "Room 224", "CSBS", "Classroom", "room-224-bevel", "Classroom 224"),
    (1, "223-O", "Room 223", "CSBS", "Classroom", "room-223-outer", "Classroom 223"),
    (1, "222", "Room 222", "CSBS", "Classroom", "room-222", "Classroom 222"),
    (1, "221", "Room 221", "CSBS", "Classroom", "room-221", "Classroom 221"),
    (1, "220-A", "HOD Room (220-A)", "CSBS", "Administrative Office", "room-hod-left", "Head of CSBS Department"),
    (1, "220", "Room 220", "CSBS", "Classroom", "room-220", "Classroom 220"),
    (1, "219", "Room 219", "CSBS", "Classroom", "room-219", "Classroom 219"),
    (1, "218", "Room 218", "CSBS", "Classroom", "room-218", "Classroom 218"),
    (1, "216", "Room 216", "CSBS", "Classroom", "room-216", "Classroom 216"),
    (1, "201", "Room 201", "ECE", "Classroom", "room-201", "ECE Classroom 201"),
    (1, "202", "202 Lab", "ECE", "Laboratory", "room-202-lab", "ECE Laboratory 202"),
    (1, "Research-Centre", "Research Centre", "ECE", "Laboratory", "room-research-centre", "ECE Research Centre"),
    (1, "205", "Room 205", "ECE", "Classroom", "room-205", "ECE Classroom 205"),
    (1, "206", "Room 206", "ECE", "Classroom", "room-206", "ECE Classroom 206"),
    (1, "207", "Room 207", "ECE", "Classroom", "room-207", "ECE Classroom 207"),
    (1, "208", "Arohana (208)", "ECE", "Seminar Hall", "room-208", "Arohana Seminar Hall"),
    (1, "HOD-1F", "HOD Room", "ECE", "Administrative Office", "room-hod-1f", "HOD Room (First Floor South-East)"),
    (1, "210", "Room 210", "ECE", "Classroom", "room-210", "ECE Classroom 210"),
    (1, "211", "PE Lab (211)", "ECE", "Laboratory", "room-211", "Power Electronics Lab"),
    (1, "212", "Room 212", "ECE", "Classroom", "room-212", "Classroom 212"),
    (1, "213", "DSP Lab (213)", "ECE", "Laboratory", "room-213-dsp", "Digital Signal Processing Lab"),
    (1, "214", "SR-2 (214)", "ECE", "Seminar Hall", "room-sr2-214", "Seminar Room 2"),
    (1, "223-COE", "COE Lab (223)", "Information Science", "Laboratory", "room-223-coe", "Centre of Excellence Lab"),
    (1, "231", "Room 231", "Information Science", "Classroom", "room-231", "Inner Corridor Room 231"),
    (1, "232", "Room 232", "Information Science", "Classroom", "room-232", "Inner Corridor Room 232"),

    (2, "319", "Room 319", "General", "Classroom", "room-319", "Classroom 319"),
    (2, "Jnana-Bhuktha", "Jnana Bhuktha", "General", "Library", "room-jnana-bhuktha", "Jnana Bhuktha Hall / Library"),
    (2, "318", "Room 318", "General", "Classroom", "room-318", "Classroom 318"),
    (2, "317", "HOD Room (317)", "General", "Faculty Office", "room-317", "HOD Room 317"),
    (2, "316", "Staff Room (316)", "General", "Faculty Office", "room-316", "Staff Room 316"),
    (2, "315", "Room 315", "General", "Classroom", "room-315", "Classroom 315"),
    (2, "313", "Room 313", "General", "Classroom", "room-313", "Classroom 313"),
    (2, "320", "Room 320", "General", "Classroom", "room-320", "Classroom 320"),
    (2, "321B", "Room 321B", "General", "Classroom", "room-321b", "Classroom 321B"),
    (2, "321A", "Room 321A", "General", "Classroom", "room-321a", "Classroom 321A"),
    (2, "322", "Room 322", "General", "Classroom", "room-322", "Classroom 322"),
    (2, "323", "Room 323", "General", "Classroom", "room-323", "Classroom 323"),
    (2, "324", "Room 324", "General", "Classroom", "room-324", "Classroom 324"),
    (2, "325", "Room 325", "General", "Classroom", "room-325", "Classroom 325"),
    (2, "PARAM", "PARAM Lab", "Computer Science", "Laboratory", "room-param-lab", "PARAM Supercomputing Laboratory"),
    (2, "Samanvaya", "Samanvaya", "General", "Seminar Hall", "room-samanvaya", "Samanvaya Activity Hall"),
    (2, "306", "Room 306", "General", "Classroom", "room-306", "Classroom 306"),
    (2, "307", "Room 307", "General", "Classroom", "room-307", "Classroom 307"),
    (2, "308", "Room 308", "General", "Classroom", "room-308", "Classroom 308"),
    (2, "309", "Room 309", "General", "Classroom", "room-309", "Classroom 309"),
    (2, "310", "Room 310", "General", "Classroom", "room-310", "Inner Corridor Room 310"),
    (2, "311", "Room 311", "General", "Classroom", "room-311", "Inner Corridor Room 311"),
    (2, "327", "Room 327", "General", "Classroom", "room-327", "Inner Corridor Room 327"),
    (2, "328", "Room 328", "General", "Classroom", "room-328", "Inner Corridor Room 328"),
    (2, "329", "Room 329", "General", "Classroom", "room-329", "Inner Corridor Room 329"),
    (2, "330", "Room 330", "General", "Classroom", "room-330", "Inner Corridor Room 330"),

    (3, "Asthra", "Asthra Lab", "Computer Science", "Laboratory", "room-asthra", "Asthra High-Performance Lab"),
    (3, "414", "Room 414", "Civil Engineering", "Classroom", "room-414", "Civil Classroom 414"),
    (3, "413-A", "HOD Room (413-A)", "Civil Engineering", "Administrative Office", "room-413a", "Head of Civil Engineering Department"),
    (3, "413-B", "Faculty Room (413-B)", "Civil Engineering", "Faculty Office", "room-413b", "Civil Faculty Office 413-B"),
    (3, "413-C", "Faculty Room (413-C)", "Civil Engineering", "Faculty Office", "room-413c", "Civil Faculty Office 413-C"),
    (3, "413-F", "Faculty Room (413-F)", "Civil Engineering", "Faculty Office", "room-413f", "Civil Faculty Office 413-F"),
    (3, "413-E", "Faculty Room (413-E)", "Civil Engineering", "Faculty Office", "room-413e", "Civil Faculty Office 413-E"),
    (3, "Civil-Lab", "Civil Lab", "Civil Engineering", "Laboratory", "room-civil-lab-left", "Civil Engineering Main Laboratory"),
    (3, "410", "Room 410", "Civil Engineering", "Classroom", "room-410", "Civil Classroom 410"),
    (3, "415", "Room 415", "General", "Classroom", "room-415", "Classroom 415"),
    (3, "416-A", "Room 416-A", "General", "Classroom", "room-416a", "Classroom 416-A"),
    (3, "416-B", "Room 416-B", "General", "Classroom", "room-416b", "Classroom 416-B"),
    (3, "417", "Room 417", "General", "Classroom", "room-417", "Classroom 417"),
    (3, "418", "Room 418", "General", "Classroom", "room-418", "Classroom 418"),
    (3, "419", "Room 419", "General", "Classroom", "room-419", "Classroom 419"),
    (3, "422", "Room 422", "General", "Classroom", "room-422", "Classroom 422"),
    (3, "423", "Room 423", "General", "Classroom", "room-423", "Classroom 423"),
    (3, "424", "Room 424", "General", "Classroom", "room-424", "Classroom 424"),
    (3, "425", "Room 425", "General", "Classroom", "room-425", "Classroom 425"),
    (3, "426", "Room 426", "General", "Classroom", "room-426", "Classroom 426"),
    (3, "427", "Room 427", "General", "Classroom", "room-427", "Classroom 427"),
    (3, "Airavath", "Airavath Lab", "Computer Science", "Laboratory", "room-airavath", "Airavath Cloud & Computing Lab"),
    (3, "HOD-3F", "HOD Room", "Computer Science", "Administrative Office", "room-hod-3f", "HOD Room (Third Floor South-East)"),
    (3, "406", "Room 406", "General", "Classroom", "room-406", "Classroom 406"),
    (3, "405", "Room 405", "General", "Classroom", "room-405", "Classroom 405"),
    (3, "404", "Pichai Lab (404)", "Computer Science", "Laboratory", "room-404", "Sundar Pichai Computing Lab"),
    (3, "403", "Room 403", "General", "Classroom", "room-403", "Classroom 403"),
    (3, "413-G", "Room 413-G", "Civil Engineering", "Classroom", "room-413g", "Civil Room 413-G"),
    (3, "413", "Room 413", "Civil Engineering", "Classroom", "room-413", "Civil Classroom 413"),
    (3, "CIVIL-COE", "Civil COE", "Civil Engineering", "Laboratory", "room-civil-coe", "Civil Centre of Excellence"),
    (3, "Civil-Lib", "Civil Library", "Civil Engineering", "Library", "room-civil-lib", "Civil Departmental Library"),
    (3, "408", "Room 408", "General", "Classroom", "room-408", "Inner Corridor Room 408"),
    (3, "409", "Room 409", "General", "Classroom", "room-409", "Inner Corridor Room 409"),
]

def seed_rooms(conn: sqlite3.Connection) -> int:
    """Idempotently seed all verified rooms into `rooms` on the supplied connection."""
    conn.execute("PRAGMA foreign_keys = ON;")
    c = conn.cursor()
    floor_map = {
        r[0]: r[1] for r in c.execute("SELECT floor_number, id FROM floors").fetchall()
    }

    existing_cols = {r[1] for r in c.execute("PRAGMA table_info(rooms)").fetchall()}
    if "is_restricted" not in existing_cols:
        c.execute("ALTER TABLE rooms ADD COLUMN is_restricted INTEGER NOT NULL DEFAULT 0;")

    count = 0
    for fl_num, rnum, rname, dept, cat, svg_id, desc in rooms_data:
        if fl_num not in floor_map:
            continue
        fid = floor_map[fl_num]
        is_restr = 1 if (fl_num == 0 and rnum == "Principal") else 0
        row_desc = (
            "Principal's Chamber — Restricted Area (Public navigation & transit prohibited)."
            if is_restr
            else desc
        )
        c.execute(
            """INSERT OR IGNORE INTO rooms
               (floor_id, room_number, room_name, department, category, svg_element_id, is_restricted, description)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (fid, rnum, rname, dept, cat, svg_id, is_restr, row_desc),
        )
        if is_restr:
            c.execute(
                "UPDATE rooms SET is_restricted = 1, description = ? WHERE floor_id = ? AND room_number = ?;",
                (row_desc, fid, rnum),
            )
        count += 1

    conn.commit()
    return count


if __name__ == "__main__":
    db_path = os.path.join(os.path.dirname(__file__), "campus.db")
    connection = sqlite3.connect(db_path)
    inserted = seed_rooms(connection)
    total = connection.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
    connection.close()
    print(f"Processed {inserted} rooms. Total in DB: {total}")
