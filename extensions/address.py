import asyncio
import html
import random
import re
import secrets
import string

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
    Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
)

from extensions.common import render_card

COUNTRIES = {
    "bd": {
        "name": "Bangladesh", "flag": "🇧🇩",
        "male": ["Arif", "Tanvir", "Sakib", "Rakib", "Hasan", "Mehedi",
                 "Rahim", "Karim", "Imran", "Fahim", "Nayeem", "Sabbir",
                 "Rashed", "Mamun", "Jamal"],
        "female": ["Nusrat", "Fatima", "Ayesha", "Jannat", "Priya",
                   "Nadia", "Sumaiya", "Tasnim", "Farhana", "Rina",
                   "Shila", "Mariam", "Sadia", "Lamia", "Tania"],
        "last": ["Rahman", "Hossain", "Ahmed", "Khan", "Ali", "Islam",
                 "Uddin", "Chowdhury", "Hasan", "Begum", "Akter",
                 "Sultana", "Mia", "Sarkar", "Das"],
        "cities": [("Dhaka", "Dhaka", "1205"), ("Chattogram", "Chattogram", "4000"),
                   ("Sylhet", "Sylhet", "3100"), ("Khulna", "Khulna", "9000"),
                   ("Rajshahi", "Rajshahi", "6000"), ("Barishal", "Barishal", "8200"),
                   ("Rangpur", "Rangpur", "5400"), ("Mymensingh", "Mymensingh", "2200"),
                   ("Cumilla", "Chattogram", "3500"), ("Narayanganj", "Dhaka", "1400")],
        "streets": ["House {n}, Road {n}, Dhanmondi", "Flat {n}B, Gulshan-{n}",
                    "House {n}, Road {n}, Banani", "Holding {n}, Mirpur-{n}",
                    "House {n}, Block {L}, Bashundhara R/A",
                    "Flat {n}A, Uttara Sector {n}"],
        "phone": lambda: "+880 1{}-{}-{}".format(
            random.choice("3456789"),
            "".join(random.choices("0123456789", k=4)),
            "".join(random.choices("0123456789", k=4))),
    },
    "us": {
        "name": "United States", "flag": "🇺🇸",
        "male": ["James", "John", "Robert", "Michael", "William", "David",
                 "Richard", "Joseph", "Thomas", "Charles", "Daniel",
                 "Matthew", "Anthony", "Mark", "Donald"],
        "female": ["Mary", "Patricia", "Jennifer", "Linda", "Elizabeth",
                   "Barbara", "Susan", "Jessica", "Sarah", "Karen",
                   "Nancy", "Lisa", "Betty", "Margaret", "Sandra"],
        "last": ["Smith", "Johnson", "Williams", "Brown", "Jones",
                 "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
                 "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson"],
        "cities": [("New York", "NY", "10001"), ("Los Angeles", "CA", "90001"),
                   ("Chicago", "IL", "60601"), ("Houston", "TX", "77001"),
                   ("Phoenix", "AZ", "85001"), ("Philadelphia", "PA", "19101"),
                   ("San Antonio", "TX", "78201"), ("San Diego", "CA", "92101"),
                   ("Dallas", "TX", "75201"), ("Austin", "TX", "73301")],
        "streets": ["{n} Main St", "{n} Oak Avenue", "{n} Maple Drive",
                    "{n} Cedar Lane", "{n} Elm Street",
                    "Apt {n}, {n} Park Avenue", "{n} Washington Blvd"],
        "phone": lambda: "+1 ({}) {}-{}".format(
            random.choice([212, 310, 415, 512, 713, 312, 202, 617]),
            random.randint(200, 999), random.randint(1000, 9999)),
    },
    "uk": {
        "name": "United Kingdom", "flag": "🇬🇧",
        "male": ["Oliver", "George", "Harry", "Jack", "Jacob", "Noah",
                 "Charlie", "Thomas", "Oscar", "James", "William",
                 "Henry", "Alfie", "Leo", "Archie"],
        "female": ["Olivia", "Amelia", "Isla", "Ava", "Mia", "Grace",
                   "Freya", "Ivy", "Ella", "Charlotte", "Evie", "Sophie",
                   "Lily", "Sophia", "Emily"],
        "last": ["Smith", "Jones", "Taylor", "Brown", "Williams",
                 "Wilson", "Johnson", "Davies", "Robinson", "Wright",
                 "Thompson", "White", "Harris", "Martin", "Clark"],
        # UK has no states/provinces.
        "cities": [("London", "N/A", "SW1A 1AA"),
                   ("Manchester", "N/A", "M1 1AA"),
                   ("Birmingham", "N/A", "B1 1AA"),
                   ("Leeds", "N/A", "LS1 1AA"),
                   ("Glasgow", "N/A", "G1 1AA"),
                   ("Liverpool", "N/A", "L1 1AA"),
                   ("Bristol", "N/A", "BS1 1AA"),
                   ("Edinburgh", "N/A", "EH1 1AA")],
        "streets": ["{n} High Street", "{n} Station Road", "{n} Church Lane",
                    "Flat {n}, {n} King Street", "{n} Victoria Road",
                    "{n} Queen's Avenue"],
        "phone": lambda: "+44 7{} {}".format(
            random.randint(100, 999), random.randint(100000, 999999)),
    },
    "in": {
        "name": "India", "flag": "🇮🇳",
        "male": ["Aarav", "Arjun", "Rohan", "Vikram", "Aditya", "Rahul",
                 "Amit", "Karan", "Nikhil", "Suresh", "Rajesh", "Anil",
                 "Sanjay", "Mohan", "Dev"],
        "female": ["Priya", "Ananya", "Kavya", "Sneha", "Divya", "Meera",
                   "Nisha", "Pooja", "Riya", "Anjali", "Sunita", "Kavita",
                   "Lakshmi", "Neha", "Simran"],
        "last": ["Sharma", "Patel", "Gupta", "Mehta", "Iyer", "Reddy",
                 "Nair", "Singh", "Kumar", "Verma", "Joshi", "Agarwal",
                 "Khan", "Das", "Bose"],
        "cities": [("Mumbai", "Maharashtra", "400001"),
                   ("Delhi", "Delhi", "110001"),
                   ("Bengaluru", "Karnataka", "560001"),
                   ("Chennai", "Tamil Nadu", "600001"),
                   ("Kolkata", "West Bengal", "700001"),
                   ("Hyderabad", "Telangana", "500001"),
                   ("Pune", "Maharashtra", "411001"),
                   ("Jaipur", "Rajasthan", "302001")],
        "streets": ["{n}, MG Road", "{n}, Linking Road",
                    "Flat {n}, {n} Park Street", "{n}, Residency Road",
                    "{n}, Brigade Road", "House {n}, Sector {n}"],
        "phone": lambda: "+91 {}{} {}".format(
            random.randint(6, 9),
            "".join(random.choices("0123456789", k=4)),
            "".join(random.choices("0123456789", k=5))),
    },
    "ca": {
        "name": "Canada", "flag": "🇨🇦",
        "male": ["Liam", "Noah", "William", "James", "Logan", "Benjamin",
                 "Mason", "Ethan", "Lucas", "Jack", "Oliver", "Jacob",
                 "Alexander", "Daniel", "Henry"],
        "female": ["Emma", "Olivia", "Ava", "Sophia", "Mia", "Charlotte",
                   "Amelia", "Harper", "Ella", "Abigail", "Emily",
                   "Elizabeth", "Sofia", "Grace", "Victoria"],
        "last": ["Smith", "Brown", "Tremblay", "Martin", "Roy", "Gagnon",
                 "Wilson", "Lee", "Johnson", "MacDonald", "Taylor",
                 "Clark", "Campbell", "Moore", "White"],
        "cities": [("Toronto", "ON", "M5H 2N2"), ("Vancouver", "BC", "V6B 1A1"),
                   ("Montreal", "QC", "H2Y 1C6"), ("Calgary", "AB", "T2P 1J9"),
                   ("Ottawa", "ON", "K1P 1J1"), ("Edmonton", "AB", "T5J 2R7")],
        "streets": ["{n} Yonge Street", "{n} Queen Street W",
                    "{n} King Street E",
                    "Apt {n}, {n} Rue Sainte-Catherine",
                    "{n} Robson Street", "{n} Jasper Avenue"],
        "phone": lambda: "+1 ({}) {}-{}".format(
            random.choice([416, 604, 514, 403, 613, 647]),
            random.randint(200, 999), random.randint(1000, 9999)),
    },
    "au": {
        "name": "Australia", "flag": "🇦🇺",
        "male": ["Oliver", "Noah", "William", "Jack", "Leo", "Thomas",
                 "James", "Henry", "Charlie", "Lucas", "Alexander",
                 "Lachlan", "Cooper", "Ethan", "Mason"],
        "female": ["Charlotte", "Olivia", "Mia", "Amelia", "Ava", "Isla",
                   "Grace", "Harper", "Sophia", "Ella", "Lily", "Chloe",
                   "Ruby", "Evie", "Zoe"],
        "last": ["Smith", "Jones", "Williams", "Brown", "Wilson", "Taylor",
                 "Johnson", "White", "Martin", "Anderson", "Thompson",
                 "Nguyen", "Thomas", "Walker", "Harris"],
        "cities": [("Sydney", "NSW", "2000"), ("Melbourne", "VIC", "3000"),
                   ("Brisbane", "QLD", "4000"), ("Perth", "WA", "6000"),
                   ("Adelaide", "SA", "5000"), ("Canberra", "ACT", "2600")],
        "streets": ["{n} George Street", "{n} Collins Street",
                    "{n} Queen Street", "{n} Pitt Street",
                    "{n} Chapel Street", "{n} King William Street"],
        "phone": lambda: "+61 4{}{} {} {}".format(
            random.randint(0, 9), random.randint(10, 99),
            random.randint(100, 999), random.randint(100, 999)),
    },
    'pk': {'name': 'Pakistan', 'flag': '🇵🇰', 'male': ['Ahmed', 'Ali', 'Hassan', 'Usman', 'Bilal', 'Hamza', 'Zain', 'Omar'], 'female': ['Fatima', 'Ayesha', 'Maryam', 'Zainab', 'Hira', 'Noor', 'Iqra', 'Mahnoor'], 'last': ['Khan', 'Ahmed', 'Ali', 'Malik', 'Hussain', 'Shah', 'Iqbal', 'Raza'], 'cities': [('Karachi', 'Sindh', '74200'), ('Lahore', 'Punjab', '54000'), ('Islamabad', 'ICT', '44000'), ('Faisalabad', 'Punjab', '38000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+92 3##-#######'},
    'np': {'name': 'Nepal', 'flag': '🇳🇵', 'male': ['Arjun', 'Bishal', 'Sagar', 'Nabin', 'Ramesh', 'Dipesh', 'Anil', 'Prakash'], 'female': ['Sita', 'Gita', 'Anita', 'Sunita', 'Kabita', 'Rina', 'Mina', 'Pooja'], 'last': ['Sharma', 'Thapa', 'Gurung', 'Tamang', 'Shrestha', 'Karki', 'Adhikari', 'Poudel'], 'cities': [('Kathmandu', 'Bagmati', '44600'), ('Pokhara', 'Gandaki', '33700'), ('Lalitpur', 'Bagmati', '44700'), ('Biratnagar', 'Koshi', '56613')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+977 98########'},
    'lk': {'name': 'Sri Lanka', 'flag': '🇱🇰', 'male': ['Kasun', 'Nuwan', 'Chamara', 'Tharindu', 'Ruwan', 'Dinesh', 'Sandun', 'Lahiru'], 'female': ['Nimali', 'Sanduni', 'Tharushi', 'Dilini', 'Hashini', 'Madushani', 'Chamari', 'Ishara'], 'last': ['Perera', 'Fernando', 'Silva', 'Bandara', 'Kumara', 'Jayasuriya', 'Wickramasinghe', 'Dissanayake'], 'cities': [('Colombo', 'Western', '00100'), ('Kandy', 'Central', '20000'), ('Galle', 'Southern', '80000'), ('Jaffna', 'Northern', '40000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+94 7#-###-####'},
    'my': {'name': 'Malaysia', 'flag': '🇲🇾', 'male': ['Ahmad', 'Muhammad', 'Faiz', 'Amir', 'Hakim', 'Danish', 'Irfan', 'Azlan'], 'female': ['Nur', 'Aisyah', 'Siti', 'Farah', 'Aina', 'Mei', 'Ling', 'Priya', 'Devi', 'Kavitha'], 'last': ['Abdullah', 'Rahman', 'Tan', 'Lim', 'Wong', 'Kumar', 'Singh', 'Ahmad'], 'cities': [('Kuala Lumpur', 'Kuala Lumpur', '50000'), ('George Town', 'Penang', '10000'), ('Johor Bahru', 'Johor', '80000'), ('Ipoh', 'Perak', '30000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+60 1#-###-####'},
    'sg': {'name': 'Singapore', 'flag': '🇸🇬', 'male': ['Wei', 'Jie', 'Jun', 'Kai', 'Ethan', 'Ryan', 'Daniel', 'Aaron', 'Marcus'], 'female': ['Mei', 'Ling', 'Jia', 'Hui', 'Sarah', 'Emily', 'Grace', 'Chloe', 'Rachel', 'Nicole'], 'last': ['Tan', 'Lim', 'Lee', 'Ng', 'Ong', 'Wong', 'Goh', 'Chan'], 'cities': [('Singapore', 'Singapore', '238801'), ('Tampines', 'Singapore', '529510'), ('Woodlands', 'Singapore', '730001'), ('Jurong East', 'Singapore', '609601')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+65 9### ####'},
    'id': {'name': 'Indonesia', 'flag': '🇮🇩', 'male': ['Budi', 'Agus', 'Joko', 'Bambang', 'Dedi', 'Andi', 'Rizki', 'Fajar'], 'female': ['Siti', 'Dewi', 'Ani', 'Rina', 'Putri', 'Ayu', 'Fitri', 'Maya'], 'last': ['Santoso', 'Wijaya', 'Pratama', 'Saputra', 'Nugroho', 'Hidayat', 'Kusuma', 'Rahmawati'], 'cities': [('Jakarta', 'DKI Jakarta', '10110'), ('Surabaya', 'East Java', '60271'), ('Bandung', 'West Java', '40115'), ('Medan', 'North Sumatra', '20112')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+62 8##-####-####'},
    'th': {'name': 'Thailand', 'flag': '🇹🇭', 'male': ['Somchai', 'Anan', 'Chai', 'Prasert', 'Niran', 'Kitti', 'Arthit', 'Thanawat'], 'female': ['Malee', 'Suda', 'Niran', 'Nok', 'Araya', 'Pimchanok', 'Kanya', 'Siriporn'], 'last': ['Srisai', 'Chaiyarat', 'Boonmee', 'Thongchai', 'Rattana', 'Wongsa', 'Kaewta', 'Panya'], 'cities': [('Bangkok', 'Bangkok', '10110'), ('Chiang Mai', 'Chiang Mai', '50200'), ('Phuket', 'Phuket', '83000'), ('Khon Kaen', 'Khon Kaen', '40000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+66 8#-###-####'},
    'vn': {'name': 'Vietnam', 'flag': '🇻🇳', 'male': ['Minh', 'Tuan', 'Hung', 'Nam', 'Duc', 'Long', 'Khanh', 'Phong'], 'female': ['Linh', 'Huong', 'Mai', 'Thao', 'Ngoc', 'Anh', 'Trang', 'Phuong'], 'last': ['Nguyen', 'Tran', 'Le', 'Pham', 'Hoang', 'Vu', 'Dang', 'Bui'], 'cities': [('Ho Chi Minh City', 'Ho Chi Minh', '700000'), ('Hanoi', 'Hanoi', '100000'), ('Da Nang', 'Da Nang', '550000'), ('Can Tho', 'Can Tho', '900000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+84 9# ### ## ##'},
    'ph': {'name': 'Philippines', 'flag': '🇵🇭', 'male': ['Jose', 'Juan', 'Miguel', 'Carlo', 'Rafael', 'Angelo', 'Mark', 'Christian'], 'female': ['Maria', 'Ana', 'Rosa', 'Cristina', 'Katrina', 'Angelica', 'Bianca', 'Camille'], 'last': ['Santos', 'Reyes', 'Cruz', 'Bautista', 'Ocampo', 'Garcia', 'Mendoza', 'Torres'], 'cities': [('Manila', 'Metro Manila', '1000'), ('Quezon City', 'Metro Manila', '1100'), ('Cebu City', 'Cebu', '6000'), ('Davao City', 'Davao del Sur', '8000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+63 9##-###-####'},
    'ae': {'name': 'UAE', 'flag': '🇦🇪', 'male': ['Mohammed', 'Ahmed', 'Khalid', 'Omar', 'Youssef', 'Saeed', 'Hamdan', 'Rashid'], 'female': ['Fatima', 'Mariam', 'Aisha', 'Noor', 'Hessa', 'Latifa', 'Shamma', 'Maitha'], 'last': ['Al', 'Mansoori', 'Al', 'Falasi', 'Al', 'Suwaidi', 'Khan', 'Ahmed', 'Ali', 'Hassan', 'Ibrahim'], 'cities': [('Dubai', 'Dubai', '00000'), ('Abu Dhabi', 'Abu Dhabi', '00000'), ('Sharjah', 'Sharjah', '00000'), ('Ajman', 'Ajman', '00000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+971 5#-###-####'},
    'sa': {'name': 'Saudi Arabia', 'flag': '🇸🇦', 'male': ['Mohammed', 'Abdullah', 'Khalid', 'Fahad', 'Sultan', 'Turki', 'Nasser', 'Faisal'], 'female': ['Noura', 'Sara', 'Reem', 'Lama', 'Huda', 'Dana', 'Rana', 'Maha'], 'last': ['Al', 'Saud', 'Al', 'Qahtani', 'Al', 'Ghamdi', 'Al', 'Harbi', 'Al', 'Otaibi', 'Al', 'Shammari', 'Al', 'Dosari', 'Al', 'Mutairi'], 'cities': [('Riyadh', 'Riyadh', '11564'), ('Jeddah', 'Makkah', '21442'), ('Dammam', 'Eastern', '31461'), ('Mecca', 'Makkah', '24231')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+966 5#-###-####'},
    'qa': {'name': 'Qatar', 'flag': '🇶🇦', 'male': ['Mohammed', 'Ahmed', 'Khalid', 'Jassim', 'Hamad', 'Nasser', 'Saad', 'Ali'], 'female': ['Fatima', 'Maryam', 'Aisha', 'Noor', 'Hessa', 'Reem', 'Dana', 'Sara'], 'last': ['Al', 'Thani', 'Al', 'Kuwari', 'Al', 'Marri', 'Al', 'Hajri', 'Al', 'Ansari', 'Al', 'Sulaiti', 'Al', 'Baker', 'Al', 'Attiyah'], 'cities': [('Doha', 'Doha', '00000'), ('Al Rayyan', 'Al Rayyan', '00000'), ('Al Wakrah', 'Al Wakrah', '00000'), ('Lusail', 'Doha', '00000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+974 #### ####'},
    'kw': {'name': 'Kuwait', 'flag': '🇰🇼', 'male': ['Mohammed', 'Ahmed', 'Khalid', 'Fahad', 'Abdullah', 'Yousef', 'Salem', 'Nasser'], 'female': ['Fatima', 'Maryam', 'Aisha', 'Noor', 'Dana', 'Hessa', 'Reem', 'Sara'], 'last': ['Al', 'Sabah', 'Al', 'Mutairi', 'Al', 'Enezi', 'Al', 'Rashidi', 'Al', 'Ajmi', 'Al', 'Hajri', 'Al', 'Dosari', 'Al', 'Shammari'], 'cities': [('Kuwait City', 'Al Asimah', '13001'), ('Hawalli', 'Hawalli', '30001'), ('Salmiya', 'Hawalli', '22001'), ('Ahmadi', 'Ahmadi', '60001')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+965 #### ####'},
    'de': {'name': 'Germany', 'flag': '🇩🇪', 'male': ['Lukas', 'Felix', 'Jonas', 'Paul', 'Leon', 'Finn', 'Noah', 'Elias'], 'female': ['Mia', 'Emma', 'Hannah', 'Sophia', 'Emilia', 'Lina', 'Mila', 'Ella'], 'last': ['Mueller', 'Schmidt', 'Schneider', 'Fischer', 'Weber', 'Meyer', 'Wagner', 'Becker'], 'cities': [('Berlin', 'Berlin', '10115'), ('Munich', 'Bavaria', '80331'), ('Hamburg', 'Hamburg', '20354'), ('Cologne', 'North Rhine-Westphalia', '50667')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+49 15#-########'},
    'fr': {'name': 'France', 'flag': '🇫🇷', 'male': ['Louis', 'Gabriel', 'Raphael', 'Jules', 'Adam', 'Hugo', 'Lucas', 'Noah'], 'female': ['Jade', 'Louise', 'Emma', 'Ambre', 'Alba', 'Rose', 'Alice', 'Romy'], 'last': ['Martin', 'Bernard', 'Dubois', 'Thomas', 'Robert', 'Richard', 'Petit', 'Durand'], 'cities': [('Paris', 'Ile-de-France', '75001'), ('Lyon', 'Auvergne-Rhone-Alpes', '69001'), ('Marseille', 'Provence', '13001'), ('Toulouse', 'Occitanie', '31000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+33 6 ## ## ## ##'},
    'es': {'name': 'Spain', 'flag': '🇪🇸', 'male': ['Hugo', 'Mateo', 'Martin', 'Lucas', 'Leo', 'Daniel', 'Alejandro', 'Pablo'], 'female': ['Lucia', 'Sofia', 'Martina', 'Maria', 'Julia', 'Valeria', 'Emma', 'Alba'], 'last': ['Garcia', 'Rodriguez', 'Gonzalez', 'Fernandez', 'Lopez', 'Martinez', 'Sanchez', 'Perez'], 'cities': [('Madrid', 'Madrid', '28001'), ('Barcelona', 'Catalonia', '08001'), ('Valencia', 'Valencia', '46001'), ('Seville', 'Andalusia', '41001')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+34 6## ## ## ##'},
    'it': {'name': 'Italy', 'flag': '🇮🇹', 'male': ['Leonardo', 'Francesco', 'Alessandro', 'Lorenzo', 'Mattia', 'Andrea', 'Gabriele', 'Riccardo'], 'female': ['Sofia', 'Aurora', 'Giulia', 'Ginevra', 'Beatrice', 'Alice', 'Vittoria', 'Emma'], 'last': ['Rossi', 'Russo', 'Ferrari', 'Greco', 'Marino', 'Moretti', 'Bruno', 'Gallo'], 'cities': [('Rome', 'Lazio', '00184'), ('Milan', 'Lombardy', '20121'), ('Naples', 'Campania', '80121'), ('Turin', 'Piedmont', '10121')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+39 3## ### ####'},
    'nl': {'name': 'Netherlands', 'flag': '🇳🇱', 'male': ['Sem', 'Noah', 'Lucas', 'Daan', 'Finn', 'Milan', 'Levi', 'Luuk'], 'female': ['Emma', 'Julia', 'Mila', 'Sophie', 'Tess', 'Zoe', 'Saar', 'Evi'], 'last': ['De', 'Jong', 'Jansen', 'De', 'Vries', 'Van', 'den', 'Berg', 'Bakker', 'Visser', 'Smit', 'Meijer'], 'cities': [('Amsterdam', 'North Holland', '1011'), ('Rotterdam', 'South Holland', '3011'), ('Utrecht', 'Utrecht', '3511'), ('Eindhoven', 'North Brabant', '5611')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+31 6 ########'},
    'jp': {'name': 'Japan', 'flag': '🇯🇵', 'male': ['Haruto', 'Sota', 'Yuto', 'Hinata', 'Riku', 'Ren', 'Sora', 'Yuki'], 'female': ['Yui', 'Aoi', 'Hina', 'Mei', 'Rin', 'Sakura', 'Akari', 'Mio'], 'last': ['Sato', 'Suzuki', 'Takahashi', 'Tanaka', 'Watanabe', 'Yamamoto', 'Nakamura', 'Kobayashi'], 'cities': [('Tokyo', 'Tokyo', '100-0001'), ('Osaka', 'Osaka', '530-0001'), ('Kyoto', 'Kyoto', '600-8001'), ('Nagoya', 'Aichi', '450-0001')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+81 90-####-####'},
    'kr': {'name': 'South Korea', 'flag': '🇰🇷', 'male': ['Minjun', 'Seojun', 'Doyun', 'Jiho', 'Junseo', 'Hajun', 'Jihu', 'Yujun'], 'female': ['Seoyeon', 'Seoyun', 'Jiwoo', 'Seoa', 'Haeun', 'Harin', 'Jian', 'Sua'], 'last': ['Kim', 'Lee', 'Park', 'Choi', 'Jung', 'Kang', 'Cho', 'Yoon'], 'cities': [('Seoul', 'Seoul', '04524'), ('Busan', 'Busan', '48058'), ('Incheon', 'Incheon', '21554'), ('Daegu', 'Daegu', '41911')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+82 10-####-####'},
    'cn': {'name': 'China', 'flag': '🇨🇳', 'male': ['Wei', 'Hao', 'Jun', 'Lei', 'Tao', 'Chao', 'Jie', 'Qiang'], 'female': ['Na', 'Jing', 'Min', 'Fang', 'Lei', 'Yan', 'Juan', 'Xiu'], 'last': ['Wang', 'Li', 'Zhang', 'Liu', 'Chen', 'Yang', 'Huang', 'Zhou'], 'cities': [('Beijing', 'Beijing', '100000'), ('Shanghai', 'Shanghai', '200000'), ('Guangzhou', 'Guangdong', '510000'), ('Shenzhen', 'Guangdong', '518000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+86 13#-####-####'},
    'br': {'name': 'Brazil', 'flag': '🇧🇷', 'male': ['Miguel', 'Arthur', 'Davi', 'Gabriel', 'Bernardo', 'Samuel', 'Heitor', 'Rafael'], 'female': ['Alice', 'Helena', 'Laura', 'Maria', 'Valentina', 'Heloisa', 'Manuela', 'Giovanna'], 'last': ['Silva', 'Santos', 'Oliveira', 'Souza', 'Rodrigues', 'Ferreira', 'Alves', 'Pereira'], 'cities': [('Sao Paulo', 'Sao Paulo', '01310-100'), ('Rio de Janeiro', 'Rio de Janeiro', '20040-020'), ('Brasilia', 'Federal District', '70040-010'), ('Salvador', 'Bahia', '40020-000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+55 11 9####-####'},
    'mx': {'name': 'Mexico', 'flag': '🇲🇽', 'male': ['Santiago', 'Mateo', 'Sebastian', 'Leonardo', 'Matias', 'Emiliano', 'Diego', 'Alejandro'], 'female': ['Sofia', 'Valentina', 'Regina', 'Camila', 'Valeria', 'Ximena', 'Isabella', 'Fernanda'], 'last': ['Hernandez', 'Garcia', 'Martinez', 'Lopez', 'Gonzalez', 'Rodriguez', 'Perez', 'Sanchez'], 'cities': [('Mexico City', 'Mexico City', '06000'), ('Guadalajara', 'Jalisco', '44100'), ('Monterrey', 'Nuevo Leon', '64000'), ('Puebla', 'Puebla', '72000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+52 55 #### ####'},
    'za': {'name': 'South Africa', 'flag': '🇿🇦', 'male': ['Sipho', 'Thabo', 'Bongani', 'Sibusiso', 'Kagiso', 'Lwazi', 'Tshepo', 'Ayanda'], 'female': ['Naledi', 'Thandiwe', 'Zanele', 'Lerato', 'Ayanda', 'Nomvula', 'Precious', 'Faith'], 'last': ['Ndlovu', 'Dlamini', 'Nkosi', 'Mokoena', 'Botha', 'Pretorius', 'Van', 'der', 'Merwe', 'Naidoo'], 'cities': [('Johannesburg', 'Gauteng', '2001'), ('Cape Town', 'Western Cape', '8001'), ('Durban', 'KwaZulu-Natal', '4001'), ('Pretoria', 'Gauteng', '0002')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+27 8#-###-####'},
    'ng': {'name': 'Nigeria', 'flag': '🇳🇬', 'male': ['Chinedu', 'Emeka', 'Ibrahim', 'Musa', 'Olufemi', 'Adewale', 'Tunde', 'Segun'], 'female': ['Adaeze', 'Ngozi', 'Fatima', 'Aisha', 'Blessing', 'Temi', 'Funke', 'Halima'], 'last': ['Okafor', 'Adeyemi', 'Ibrahim', 'Musa', 'Bello', 'Ogunleye', 'Eze', 'Abubakar'], 'cities': [('Lagos', 'Lagos', '100001'), ('Abuja', 'FCT', '900001'), ('Kano', 'Kano', '700001'), ('Ibadan', 'Oyo', '200001')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+234 8## ### ####'},
    'eg': {'name': 'Egypt', 'flag': '🇪🇬', 'male': ['Mohamed', 'Ahmed', 'Mahmoud', 'Mostafa', 'Karim', 'Omar', 'Youssef', 'Hassan'], 'female': ['Fatma', 'Mariam', 'Nour', 'Salma', 'Hana', 'Farida', 'Malak', 'Jana'], 'last': ['Mohamed', 'Ahmed', 'Hassan', 'Ibrahim', 'Ali', 'Mahmoud', 'Sayed', 'Khalil'], 'cities': [('Cairo', 'Cairo', '11511'), ('Alexandria', 'Alexandria', '21511'), ('Giza', 'Giza', '12511'), ('Mansoura', 'Dakahlia', '35511')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+20 10#-####-####'},
    'tr': {'name': 'Turkey', 'flag': '🇹🇷', 'male': ['Mustafa', 'Mehmet', 'Ahmet', 'Ali', 'Huseyin', 'Hasan', 'Ibrahim', 'Ismail'], 'female': ['Fatma', 'Ayse', 'Emine', 'Hatice', 'Zeynep', 'Elif', 'Merve', 'Busra'], 'last': ['Yilmaz', 'Kaya', 'Demir', 'Sahin', 'Celik', 'Yildiz', 'Yildirim', 'Ozturk'], 'cities': [('Istanbul', 'Istanbul', '34000'), ('Ankara', 'Ankara', '06000'), ('Izmir', 'Izmir', '35000'), ('Bursa', 'Bursa', '16000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+90 5## ### ## ##'},
    'ru': {'name': 'Russia', 'flag': '🇷🇺', 'male': ['Alexander', 'Dmitry', 'Sergey', 'Andrey', 'Alexey', 'Mikhail', 'Ivan', 'Vladimir'], 'female': ['Anna', 'Maria', 'Elena', 'Olga', 'Natalia', 'Tatiana', 'Ekaterina', 'Irina'], 'last': ['Ivanov', 'Smirnov', 'Kuznetsov', 'Popov', 'Vasiliev', 'Petrov', 'Sokolov', 'Mikhailov'], 'cities': [('Moscow', 'Moscow', '101000'), ('Saint Petersburg', 'Saint Petersburg', '190000'), ('Novosibirsk', 'Novosibirsk', '630000'), ('Yekaterinburg', 'Sverdlovsk', '620000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+7 9## ###-##-##'},
    'pl': {'name': 'Poland', 'flag': '🇵🇱', 'male': ['Jan', 'Antoni', 'Franciszek', 'Aleksander', 'Jakub', 'Szymon', 'Michal', 'Mateusz'], 'female': ['Zuzanna', 'Zofia', 'Hanna', 'Maja', 'Laura', 'Julia', 'Oliwia', 'Alicja'], 'last': ['Nowak', 'Kowalski', 'Wisniewski', 'Wojcik', 'Kowalczyk', 'Lewandowski', 'Zielinska', 'Szymanska'], 'cities': [('Warsaw', 'Mazovia', '00-001'), ('Krakow', 'Lesser Poland', '31-001'), ('Wroclaw', 'Lower Silesia', '50-001'), ('Gdansk', 'Pomerania', '80-001')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+48 5## ### ###'},
    'se': {'name': 'Sweden', 'flag': '🇸🇪', 'male': ['William', 'Liam', 'Noah', 'Oliver', 'Lucas', 'Hugo', 'Elias', 'Adam'], 'female': ['Alice', 'Maja', 'Elsa', 'Astrid', 'Wilma', 'Vera', 'Ebba', 'Alma'], 'last': ['Andersson', 'Johansson', 'Karlsson', 'Nilsson', 'Eriksson', 'Larsson', 'Olsson', 'Persson'], 'cities': [('Stockholm', 'Stockholm', '111 45'), ('Gothenburg', 'Vastra Gotaland', '411 01'), ('Malmo', 'Skane', '211 01'), ('Uppsala', 'Uppsala', '753 01')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+46 7#-### ## ##'},
    'nz': {'name': 'New Zealand', 'flag': '🇳🇿', 'male': ['Oliver', 'Noah', 'Jack', 'Leo', 'Lucas', 'George', 'William', 'James'], 'female': ['Charlotte', 'Amelia', 'Isla', 'Olivia', 'Mia', 'Ava', 'Sophia', 'Harper'], 'last': ['Smith', 'Jones', 'Williams', 'Brown', 'Wilson', 'Taylor', 'Anderson', 'Thompson'], 'cities': [('Auckland', 'Auckland', '1010'), ('Wellington', 'Wellington', '6011'), ('Christchurch', 'Canterbury', '8011'), ('Hamilton', 'Waikato', '3204')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+64 2#-###-####'},
    'ie': {'name': 'Ireland', 'flag': '🇮🇪', 'male': ['Jack', 'Noah', 'James', 'Daniel', 'Conor', 'Sean', 'Cian', 'Adam'], 'female': ['Grace', 'Emily', 'Sophie', 'Amelia', 'Ava', 'Ella', 'Mia', 'Lucy'], 'last': ['Murphy', 'Kelly', 'OBrien', 'Walsh', 'Smith', 'Byrne', 'Ryan', 'Connor'], 'cities': [('Dublin', 'Leinster', 'D02'), ('Cork', 'Munster', 'T12'), ('Galway', 'Connacht', 'H91'), ('Limerick', 'Munster', 'V94')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+353 8#-###-####'},
    'ch': {'name': 'Switzerland', 'flag': '🇨🇭', 'male': ['Noah', 'Liam', 'Matteo', 'Leon', 'Luca', 'Elias', 'Gabriel', 'Julian'], 'female': ['Mia', 'Emma', 'Sofia', 'Emilia', 'Lina', 'Mila', 'Lea', 'Elena'], 'last': ['Mueller', 'Meier', 'Schmid', 'Keller', 'Weber', 'Schneider', 'Huber', 'Meyer'], 'cities': [('Zurich', 'Zurich', '8001'), ('Geneva', 'Geneva', '1201'), ('Basel', 'Basel-Stadt', '4001'), ('Bern', 'Bern', '3011')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+41 7#-###-##-##'},
    'mm': {'name': 'Myanmar', 'flag': '🇲🇲', 'male': ['Aung', 'Min', 'Zaw', 'Htun', 'Kyaw', 'Thura', 'Nanda', 'Sai'], 'female': ['May', 'Thandar', 'Ei', 'Khin', 'Su', 'Myat', 'Phyu', 'Hnin'], 'last': ['Aung', 'Win', 'Htun', 'Zaw', 'Oo', 'Min', 'Kyaw', 'Htwe'], 'cities': [('Yangon', 'Yangon', '11181'), ('Mandalay', 'Mandalay', '05021'), ('Naypyidaw', 'Naypyidaw', '15011'), ('Mawlamyine', 'Mon', '12011')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+95 9 #### #####'},
    'kh': {'name': 'Cambodia', 'flag': '🇰🇭', 'male': ['Sok', 'Dara', 'Vannak', 'Piseth', 'Rithy', 'Chamroeun', 'Veasna', 'Sopheak'], 'female': ['Sreyleak', 'Chantha', 'Kunthea', 'Malis', 'Bopha', 'Sreyneang', 'Chenda', 'Leakena'], 'last': ['Sok', 'Chan', 'Chea', 'Keo', 'Ly', 'Heng', 'Nov', 'Mao'], 'cities': [('Phnom Penh', 'Phnom Penh', '12000'), ('Siem Reap', 'Siem Reap', '17100'), ('Battambang', 'Battambang', '02000'), ('Sihanoukville', 'Preah Sihanouk', '18000')], 'streets': ['{n} Main Street', '{n} Central Avenue', 'Flat {n}, {n} Market Road', 'House {n}, Lake View Road', '{n} Garden Street', 'Apt {n}, {n} River Road'], 'phone_fmt': '+855 1#-###-###'},
}

PHONE_FMT = {'bd': '+880 1[3456789]####-####', 'us': '+1 (2##) ###-####', 'uk': '+44 7### ######', 'in': '+91 [6789]#### #####', 'ca': '+1 (4##) ###-####', 'au': '+61 4## ### ###'}
for _code, _fmt in PHONE_FMT.items():
    COUNTRIES[_code]['phone_fmt'] = _fmt

ALIASES = {
    "bangladesh": "bd", "usa": "us", "america": "us", "united states": "us",
    "uk": "uk", "gb": "uk", "england": "uk", "britain": "uk",
    "united kingdom": "uk",
    "india": "in", "canada": "ca", "australia": "au",
    "pakistan": "pk", "nepal": "np", "sri lanka": "lk", "malaysia": "my",
    "singapore": "sg", "indonesia": "id", "thailand": "th", "vietnam": "vn",
    "philippines": "ph", "uae": "ae", "emirates": "ae", "saudi": "sa",
    "saudi arabia": "sa", "qatar": "qa", "kuwait": "kw", "germany": "de",
    "france": "fr", "spain": "es", "italy": "it", "netherlands": "nl",
    "japan": "jp", "korea": "kr", "south korea": "kr", "china": "cn",
    "brazil": "br", "mexico": "mx", "south africa": "za", "nigeria": "ng",
    "egypt": "eg", "turkey": "tr", "turkiye": "tr", "russia": "ru",
    "poland": "pl", "sweden": "se", "new zealand": "nz", "ireland": "ie",
    "switzerland": "ch", "myanmar": "mm", "cambodia": "kh",
}

def _random_password(length=12):
    symbols = "!@#$%^&*()-_=+"
    pw = [secrets.choice(string.ascii_uppercase),
          secrets.choice(string.ascii_lowercase),
          secrets.choice(string.digits),
          secrets.choice(symbols)]
    pool = string.ascii_letters + string.digits + symbols
    pw += [secrets.choice(pool) for _ in range(length - 4)]
    random.SystemRandom().shuffle(pw)
    return "".join(pw)


def _resolve_country(text: str):
    text = text.strip().lower()
    if text in COUNTRIES:
        return text
    if text in ALIASES:
        return ALIASES[text]
    for code, c in COUNTRIES.items():
        if text == c["name"].lower():
            return code
    return None


def _phone_from_fmt(fmt: str) -> str:
    out, i = [], 0
    while i < len(fmt):
        ch = fmt[i]
        if ch == "#":
            out.append(random.choice("0123456789"))
        elif ch == "[" and "]" in fmt[i:]:
            j = fmt.index("]", i)
            out.append(random.choice(fmt[i + 1:j]))
            i = j
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _make_identity(code: str, gender: str | None = None) -> dict:
    c = COUNTRIES[code]
    if gender not in ("Male", "Female"):
        gender = random.choice(["Male", "Female"])
    first = random.choice(c["male"] if gender == "Male" else c["female"])
    last = random.choice(c["last"])
    city, state, postcode = random.choice(c["cities"])
    # Each {n} gets its own number.
    street = random.choice(c["streets"])
    while "{n}" in street:
        street = street.replace("{n}", str(random.randint(1, 250)), 1)
    street = street.replace("{L}", random.choice("ABCDEFGH"))
    handle = re.sub(r"[^a-z0-9]", "", f"{first}{last}".lower())
    return {
        "name": f"{first} {last}",
        "username": f"{handle}{random.randint(1000, 9999)}",
        "gender": gender,
        "street": street,
        "city": city,
        "state": state,
        "postcode": postcode,
        "phone": _phone_from_fmt(c["phone_fmt"]) if c.get("phone_fmt") else c["phone"](),
        "password": _random_password(),
        "country": c["name"],
    }


def _identity_text(code: str, ident: dict) -> str:
    c = COUNTRIES[code]
    esc = html.escape
    return "\n".join([
        f"{c['flag']} <b>Address — {esc(c['name'])}</b>",
        "",
        f"<b>Full Name:</b> <code>{esc(ident['name'])}</code>",
        f"<b>Username:</b> <code>{esc(ident['username'])}</code>",
        f"<b>Gender:</b> <code>{ident['gender']}</code>",
        f"<b>Street:</b> <code>{esc(ident['street'])}</code>",
        f"<b>City/Town:</b> <code>{esc(ident['city'])}</code>",
        f"<b>State/Province:</b> <code>{esc(ident['state'])}</code>",
        f"<b>Postal Code:</b> <code>{esc(ident['postcode'])}</code>",
        f"<b>Phone Number:</b> <code>{esc(ident['phone'])}</code>",
        f"<b>Password:</b> <code>{esc(ident['password'])}</code>",
        f"<b>Country:</b> <code>{esc(ident['country'])}</code>",
        "",
        "<blockquote expandable>Usage Note\n"
        "⚠️ Randomly generated data for testing purposes only.</blockquote>",
    ])


def _identity_card(code: str, ident: dict):
    return render_card(
        ident["name"],
        subtitle=f"Identity Card — {ident['country']}",
        badge=code.upper(),
        rows=[
            ("Username", ident["username"]),
            ("Gender", ident["gender"]),
            ("Street", ident["street"]),
            ("City/Town", ident["city"]),
            ("State/Province", ident["state"]),
            ("Postal Code", ident["postcode"]),
            ("Phone Number", ident["phone"]),
            ("Password", ident["password"]),
        ],
    )


def generate_identity(code: str) -> str:
    return _identity_text(code, _make_identity(code))


def _country_list_text() -> str:
    lines = ["🌍 <b>Supported countries:</b>\n"]
    for code, c in COUNTRIES.items():
        lines.append(f"{c['flag']} {c['name']} — <code>/fake {code}</code>")
    lines.append("\nExample: <code>/fake bd</code> or <code>/fake us 3</code> (max 5).")
    return "\n".join(lines)


# Older PTB lacks style=; detect once, degrade to plain.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _fake_keyboard(code: str, gender=None):
    data = f"fake:regen:{code}"
    if gender in ("Male", "Female"):
        data += ":" + gender[0].lower()
    if _BTN_STYLE:
        btn = InlineKeyboardButton(
            "🔄 Regenerate", callback_data=data, style="primary")
    else:
        btn = InlineKeyboardButton("🔄 Regenerate", callback_data=data)
    return InlineKeyboardMarkup([[btn]])


async def _reply_html(update, text, **kwargs):
    try:
        await update.message.reply_text(text, parse_mode="HTML", **kwargs)
    except BadRequest as e:
        if "parse" not in str(e).lower() \
                and "entities" not in str(e).lower():
            raise
        await update.message.reply_text(text, **kwargs)


async def send_identity_message(msg, code: str, gender=None):
    ident = _make_identity(code, gender)
    text = _identity_text(code, ident)
    png = None
    if len(text) <= 1024:
        try:
            png = await asyncio.to_thread(_identity_card, code, ident)
        except Exception:
            png = None
    if png:
        try:
            await msg.reply_photo(
                png, caption=text, parse_mode="HTML",
                reply_markup=_fake_keyboard(code, ident["gender"]))
            return
        except Exception:
            pass
    await msg.reply_text(text, parse_mode="HTML",
                         reply_markup=_fake_keyboard(code, ident["gender"]))


async def _send_identity(update, code: str, gender=None):
    await send_identity_message(update.message, code, gender)


async def fake_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = [a.lower() for a in context.args]
    if args and args[0] in ("list", "help", "countries"):
        await _reply_html(update, _country_list_text())
        return
    count = 1
    gender = None
    words = []
    for a in args:
        if a.isdigit():
            count = max(1, min(5, int(a)))
        elif a in ("male", "man", "boy"):
            gender = "Male"
        elif a in ("female", "woman", "girl"):
            gender = "Female"
        else:
            words.append(a)
    if not words:
        await _reply_html(
            update,
            "🪪 <b>Fake Identity Generator</b>\n\n"
            "Provide a country name or code.\n"
            "Example: <code>/fake united kingdom</code> or "
            "<code>/fake bd</code>\n"
            "All countries: <code>/fake list</code>")
        return
    code = _resolve_country(" ".join(words))
    if code is None:
        await _reply_html(
            update,
            f"❌ Unknown country: {html.escape(' '.join(words))}\n\n"
            + _country_list_text(),
        )
        return
    for _ in range(count):
        await _send_identity(update, code, gender)


async def fake_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await q.answer()
    except Exception:
        pass
    parts = (q.data or "").split(":")
    if len(parts) not in (3, 4) or parts[1] != "regen":
        return
    code = parts[2]
    if code not in COUNTRIES:
        return
    gender = {"m": "Male", "f": "Female"}.get(
        parts[3] if len(parts) > 3 else "")
    ident = _make_identity(code, gender)
    text = _identity_text(code, ident)
    if q.message is not None and q.message.photo \
            and len(text) <= 1024:
        png = None
        try:
            png = await asyncio.to_thread(_identity_card, code, ident)
        except Exception:
            png = None
        if png:
            try:
                await q.edit_message_media(
                    InputMediaPhoto(png, caption=text,
                                    parse_mode="HTML"),
                    reply_markup=_fake_keyboard(code, ident["gender"]))
                return
            except BadRequest:
                pass
        try:
            await q.edit_message_caption(
                caption=text, parse_mode="HTML",
                reply_markup=_fake_keyboard(code, ident["gender"]))
        except BadRequest:
            pass
        return
    try:
        await q.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=_fake_keyboard(code, ident["gender"]))
    except BadRequest:
        pass


def register(app):
    app.add_handler(CommandHandler("fake", fake_cmd))
    app.add_handler(CallbackQueryHandler(fake_callback, pattern="^fake:"))
