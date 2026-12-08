-- =============================================================================
-- Smart College Indoor Navigation System
-- SQLite Database Schema (schema.sql)
-- =============================================================================

-- Enforce foreign key constraints
PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- 1. Buildings Table
-- Defines distinct physical buildings/blocks on campus.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS buildings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    building_code TEXT NOT NULL UNIQUE,       -- Short identifier, e.g., 'MAIN', 'TECH', 'LIB'
    building_name TEXT NOT NULL UNIQUE,       -- Full name, e.g., 'Main Academic Block'
    description TEXT,                         -- Optional overview or notes
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 2. Floors Table
-- Represents individual levels/floors within a specific building.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS floors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    building_id INTEGER NOT NULL,
    floor_number INTEGER NOT NULL,            -- Numerical ordering: 0 for Ground, 1 for 1st, -1 for Basement
    floor_name TEXT NOT NULL,                 -- e.g., 'Ground Floor', 'First Floor'
    map_path TEXT,                            -- Relative path to SVG map file, e.g., 'maps/main_floor_1.svg'
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (building_id) REFERENCES buildings (id) ON DELETE CASCADE,
    UNIQUE (building_id, floor_number),
    UNIQUE (building_id, floor_name)
);

-- -----------------------------------------------------------------------------
-- 3. Rooms Table
-- Stores academic and administrative room inventory.
-- Note: Pure inventory and room metadata. Completely separated from
-- the pathfinding graph (navigation_nodes and navigation_edges).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id INTEGER NOT NULL,
    room_number TEXT NOT NULL,                -- Room identifier/code, e.g., '101', 'LH-2'
    room_name TEXT NOT NULL,                  -- Display name, e.g., 'Computer Science Lab 1'
    department TEXT,                          -- Department, e.g., 'Computer Science & Engineering'
    category TEXT NOT NULL CHECK (            -- Functional categorization
        category IN (
            'Classroom',
            'Laboratory',
            'Faculty Office',
            'Administrative Office',
            'Seminar Hall',
            'Auditorium',
            'Library',
            'Conference Room',
            'Utility',
            'Other'
        )
    ),
    svg_element_id TEXT,                      -- Corresponding SVG element ID in the floor map (<polygon id="...">)
    is_restricted INTEGER NOT NULL DEFAULT 0 CHECK (is_restricted IN (0, 1)), -- 1 if restricted from public transit/routing
    description TEXT,                         -- Optional details (capacity, equipment, office hours)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (floor_id) REFERENCES floors (id) ON DELETE CASCADE,
    UNIQUE (floor_id, room_number)
);

-- -----------------------------------------------------------------------------
-- 4. Facilities Table
-- Points of interest, utilities, and emergency amenities on campus floors.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS facilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id INTEGER NOT NULL,
    facility_name TEXT NOT NULL,              -- e.g., 'Men Restroom Block A', 'Water Cooler F1'
    category TEXT NOT NULL CHECK (            -- Amenity categorization
        category IN (
            'Restroom (Men)',
            'Restroom (Women)',
            'Restroom (Gender-Neutral / Accessible)',
            'Water Dispenser',
            'Elevator',
            'Staircase',
            'Emergency Exit',
            'Fire Extinguisher',
            'First Aid / Medical',
            'Cafeteria / Canteen',
            'Help Desk / Reception',
            'Other'
        )
    ),
    svg_element_id TEXT,                      -- SVG element ID in floor map
    x_coord REAL,                             -- Verified X coordinate in map space
    y_coord REAL,                             -- Verified Y coordinate in map space
    description TEXT,                         -- Accessibility notes, operational hours
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (floor_id) REFERENCES floors (id) ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 5. Navigation Nodes Table
-- Graph vertices representing key points in corridors, door entrances,
-- staircases, and elevators used by Dijkstra & Yen's algorithms.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS navigation_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id INTEGER NOT NULL,
    node_type TEXT NOT NULL CHECK (
        node_type IN (
            'room',                   -- Selectable room node
            'room_door',              -- Actual room entrance/doorstep
            'corridor_waypoint',      -- Hallway junction or waypoint
            'corridor_intersection',  -- Three-way or four-way hallway branch
            'facility_entrance',      -- Entry point of an amenity
            'stair_entry',            -- Entry point leading onto a staircase
            'stair_landing',          -- Landing connecting vertical flights
            'elevator_door',          -- Elevator entrance point
            'building_entrance',      -- Main ingress/egress from outdoors
            'emergency_exit'          -- Designated emergency egress
        )
    ),
    x_coord REAL NOT NULL,                    -- Horizontal position in 2D SVG canvas units
    y_coord REAL NOT NULL,                    -- Vertical position in 2D SVG canvas units
    room_id INTEGER,                          -- Associated room if node is a room/door
    facility_id INTEGER,                      -- Associated facility if node is an amenity entrance
    staircase_id INTEGER,                     -- Associated staircase ID if node is stair_entry/stair_landing
    door_angle REAL DEFAULT 0.0,              -- Orientation angle (degrees) of door marker in SVG
    is_restricted INTEGER NOT NULL DEFAULT 0 CHECK (is_restricted IN (0, 1)), -- 1 if node lies inside a restricted zone
    label TEXT,                               -- Human-readable label (e.g., 'Junction C2-North')
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (floor_id) REFERENCES floors (id) ON DELETE CASCADE,
    FOREIGN KEY (room_id) REFERENCES rooms (id) ON DELETE SET NULL,
    FOREIGN KEY (facility_id) REFERENCES facilities (id) ON DELETE SET NULL,
    CONSTRAINT chk_node_coords CHECK (x_coord >= 0 AND y_coord >= 0)
);

-- -----------------------------------------------------------------------------
-- 5b. Staircases Table
-- Stores verified staircase identities, landing positions, and floor links.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS staircases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stair_code TEXT NOT NULL,                 -- Shaft identifier, e.g., 'STAIR_CORE_NE'
    floor_id INTEGER NOT NULL,
    entry_node_id INTEGER,
    landing_node_id INTEGER,
    x_coord REAL NOT NULL,
    y_coord REAL NOT NULL,
    label TEXT NOT NULL,                      -- Label from original SVG map
    connects_to_floors TEXT,                  -- Verified connected floors
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (floor_id) REFERENCES floors (id) ON DELETE CASCADE,
    FOREIGN KEY (entry_node_id) REFERENCES navigation_nodes (id) ON DELETE SET NULL,
    FOREIGN KEY (landing_node_id) REFERENCES navigation_nodes (id) ON DELETE SET NULL,
    UNIQUE (stair_code, floor_id)
);

-- -----------------------------------------------------------------------------
-- 6. Navigation Edges Table
-- Graph links representing walkable paths between navigation nodes.
-- Supports both horizontal hallway segments and vertical transitions (stairs/lifts).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS navigation_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_node_id INTEGER NOT NULL,
    end_node_id INTEGER NOT NULL,
    distance_metres REAL NOT NULL CHECK (distance_metres > 0), -- Measured real-world walkable distance
    edge_type TEXT NOT NULL DEFAULT 'corridor' CHECK (
        edge_type IN (
            'corridor',               -- Standard indoor walkway
            'staircase',              -- Vertical stair transition
            'elevator',               -- Vertical elevator transition
            'ramp',                   -- Wheelchair accessible ramp
            'outdoor_path'            -- Inter-building path
        )
    ),
    is_blocked INTEGER NOT NULL DEFAULT 0 CHECK (is_blocked IN (0, 1)),         -- 1 if temporarily closed for maintenance
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),       -- 1 if distance verified against physical measurements
    connection_verified INTEGER NOT NULL DEFAULT 1 CHECK (connection_verified IN (0, 1)), -- 1 if physical connection is confirmed on blueprints
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (start_node_id) REFERENCES navigation_nodes (id) ON DELETE CASCADE,
    FOREIGN KEY (end_node_id) REFERENCES navigation_nodes (id) ON DELETE CASCADE,
    CHECK (start_node_id != end_node_id),
    UNIQUE (start_node_id, end_node_id)
);

-- -----------------------------------------------------------------------------
-- 7. Administrators Table
-- Administrative users authorized to manage maps, rooms, nodes, and settings.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS administrators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,              -- Argon2 / Scrypt / PBKDF2 hash via Werkzeug
    email TEXT UNIQUE,
    role TEXT NOT NULL DEFAULT 'admin' CHECK (role IN ('superadmin', 'admin', 'editor')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 8. Uploaded Maps Table
-- Audit trail and version history of floor map SVG files uploaded by administrators.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS uploaded_maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id INTEGER NOT NULL,
    file_path TEXT NOT NULL,                  -- Storage path relative to project static directory
    original_filename TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes > 0),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    uploaded_by INTEGER,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (floor_id) REFERENCES floors (id) ON DELETE CASCADE,
    FOREIGN KEY (uploaded_by) REFERENCES administrators (id) ON DELETE SET NULL
);

-- -----------------------------------------------------------------------------
-- 9. Navigation Settings Table
-- Configurable parameters for the Dijkstra and Yen's pathfinding engines.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS navigation_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL,
    setting_type TEXT NOT NULL DEFAULT 'float' CHECK (setting_type IN ('string', 'int', 'float', 'boolean', 'json')),
    description TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- =============================================================================
-- Indexes for High-Performance Queries & Foreign Keys
-- =============================================================================

-- Floors
CREATE INDEX IF NOT EXISTS idx_floors_building ON floors (building_id);
CREATE INDEX IF NOT EXISTS idx_floors_order ON floors (floor_number);

-- Rooms
CREATE INDEX IF NOT EXISTS idx_rooms_floor ON rooms (floor_id);
CREATE INDEX IF NOT EXISTS idx_rooms_category ON rooms (category);
CREATE INDEX IF NOT EXISTS idx_rooms_department ON rooms (department);
CREATE INDEX IF NOT EXISTS idx_rooms_number ON rooms (room_number);
CREATE INDEX IF NOT EXISTS idx_rooms_svg_elem ON rooms (svg_element_id);

-- Facilities
CREATE INDEX IF NOT EXISTS idx_facilities_floor ON facilities (floor_id);
CREATE INDEX IF NOT EXISTS idx_facilities_category ON facilities (category);

-- Navigation Nodes
CREATE INDEX IF NOT EXISTS idx_nodes_floor ON navigation_nodes (floor_id);
CREATE INDEX IF NOT EXISTS idx_nodes_type ON navigation_nodes (node_type);
CREATE INDEX IF NOT EXISTS idx_nodes_room ON navigation_nodes (room_id);
CREATE INDEX IF NOT EXISTS idx_nodes_facility ON navigation_nodes (facility_id);

-- Navigation Edges
CREATE INDEX IF NOT EXISTS idx_edges_start ON navigation_edges (start_node_id);
CREATE INDEX IF NOT EXISTS idx_edges_end ON navigation_edges (end_node_id);
CREATE INDEX IF NOT EXISTS idx_edges_type ON navigation_edges (edge_type);
CREATE INDEX IF NOT EXISTS idx_edges_blocked ON navigation_edges (is_blocked);

-- Uploaded Maps
CREATE INDEX IF NOT EXISTS idx_uploaded_maps_floor ON uploaded_maps (floor_id);
