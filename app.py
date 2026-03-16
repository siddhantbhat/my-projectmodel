from flask import Flask, render_template, jsonify, request
import cv2
import numpy as np
import base64
from ultralytics import YOLO
import requests
import pytesseract
from PIL import Image
import io
from threading import Lock
import os
import serial
import serial.tools.list_ports
import time
import threading
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from twilio.rest import Client
import geocoder
import atexit

app = Flask(__name__, template_folder="templates")
app.secret_key = "visionassist2025"

# ==================== API KEYS ====================
GEMINI_API_KEY = "AIzaSyDl9ZLcFVhC956XjWpGQ74MamMsCxbwalA"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent"

GROQ_API_KEY = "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"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

# ==================== TWILIO SMS CONFIG ====================
TWILIO_ACCOUNT_SID = "your_twilio_sid"
TWILIO_AUTH_TOKEN = "your_twilio_token"
TWILIO_PHONE_NUMBER = "+1234567890"
EMERGENCY_PHONE_NUMBER = "+1987654321"

# ==================== EMAIL CONFIG ====================
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587
EMAIL_ADDRESS = "your_email@gmail.com"
EMAIL_PASSWORD = "your_app_password"
EMERGENCY_EMAIL = "emergency_contact@gmail.com"

# ==================== ARDUINO DUAL SENSOR SETUP ====================
arduino_connected = False
arduino = None
front_distance = "0"
ground_distance = "0"
ground_status = "NORMAL"
steps = "0"
sonar_active = True
serial_lock = Lock()
arduino_port = "COM10"  # Fixed port

# Detection mode
detection_mode = "normal"  # "normal" or "rapid"

# Configure Tesseract
try:
    pytesseract.pytesseract.tesseract_cmd = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
    TESSERACT_AVAILABLE = os.path.exists(r'C:\Program Files\Tesseract-OCR\tesseract.exe')
except:
    TESSERACT_AVAILABLE = False
    print("⚠️ Tesseract not found - using AI fallback")

# Load YOLO
try:
    yolo_model = YOLO("yolov8n.pt")
    print("✅ YOLO model loaded")
except Exception as e:
    print(f"❌ YOLO error: {e}")
    yolo_model = None

# Store states
latest_objects = []
camera_active = False
voice_paused = False
camera_lock = Lock()
sos_active = False
sos_timer = None
emergency_contacts = []

# Load emergency contacts
def load_emergency_contacts():
    global emergency_contacts
    try:
        if os.path.exists('emergency_contacts.json'):
            with open('emergency_contacts.json', 'r') as f:
                emergency_contacts = json.load(f)
        else:
            emergency_contacts = [
                {"name": "Emergency Services", "number": "911", "email": "", "method": "call"},
                {"name": "Family Member", "number": "", "email": "", "method": "sms"}
            ]
    except Exception as e:
        print(f"Error loading contacts: {e}")
        emergency_contacts = []

load_emergency_contacts()

def find_arduino_port():
    """Find Arduino on COM10 specifically"""
    print(f"\n🔍 Checking for Arduino on COM10...")
    try:
        # Test COM10 directly
        test_ser = serial.Serial("COM10", 9600, timeout=2)
        time.sleep(2)
        
        test_ser.write(b'\n')
        time.sleep(0.5)
        
        if test_ser.in_waiting:
            response = test_ser.readline().decode().strip()
            print(f"    Response: {response}")
            
            # Check if it's our Arduino
            if "ARDUINO" in response or "DISTANCE:" in response or "SENSORS" in response:
                test_ser.close()
                print(f"✅ Arduino found on COM10")
                return "COM10"
        
        test_ser.close()
    except:
        pass
    
    print("❌ No Arduino found on COM10. Will run in demo mode.")
    return None

def init_arduino():
    """Initialize Arduino on COM10"""
    global arduino, arduino_connected, front_distance, ground_distance, ground_status, steps
    
    # Check COM10
    found_port = find_arduino_port()
    
    if not found_port:
        arduino_connected = False
        return False
    
    try:
        arduino = serial.Serial(found_port, 9600, timeout=1)
        time.sleep(2)
        
        arduino.reset_input_buffer()
        arduino.reset_output_buffer()
        
        arduino_connected = True
        print(f"✅ Arduino connected on {found_port}")
        
        threading.Thread(target=read_serial, daemon=True).start()
        return True
        
    except Exception as e:
        print(f"❌ Arduino connection error: {e}")
        arduino_connected = False
        return False

def read_serial():
    """Read data from Arduino - handles both sensors internally"""
    global front_distance, ground_distance, ground_status, steps, arduino_connected
    
    while sonar_active:
        if arduino and arduino_connected:
            try:
                with serial_lock:
                    if arduino.in_waiting > 0:
                        data = arduino.readline().decode().strip()
                        
                        if data:
                            print(f"📡 Raw: {data}")
                            
                            # Parse SENSORS format (if using dual sensors)
                            if data.startswith("SENSORS|"):
                                parts = data.split('|')[1].split(',')
                                if len(parts) >= 4:
                                    front_distance = parts[0]  # This will be displayed
                                    steps = parts[1]
                                    ground_distance = parts[2]  # Internal use only
                                    ground_status = parts[3]    # Internal use only
                                    print(f"📡 Display: {front_distance} cm | Internal Ground: {ground_distance} cm [{ground_status}]")
                            
                            # Parse DISTANCE format (your current code)
                            elif data.startswith("DISTANCE:"):
                                try:
                                    parts = data.split(',')
                                    dist_part = parts[0].split(':')[1]
                                    steps_part = parts[1].split(':')[1]
                                    alert_part = parts[2].split(':')[1]
                                    
                                    # Store in both variables (front for display, ground for internal)
                                    front_distance = dist_part
                                    steps = steps_part
                                    
                                    # For ground sensor, we can use the same value or a separate one
                                    # If you have a second sensor, modify your Arduino code to send both
                                    ground_distance = dist_part  # Will be updated when you have second sensor
                                    
                                    # Determine ground status based on distance
                                    dist_val = float(dist_part)
                                    if dist_val < 10 and dist_val > 0:
                                        ground_status = "DROP"
                                    elif dist_val < 30 and dist_val > 0:
                                        ground_status = "OBSTACLE"
                                    else:
                                        ground_status = "NORMAL"
                                    
                                    print(f"📡 Display: {front_distance} cm | Internal Ground: {ground_distance} cm [{ground_status}]")
                                
                                except Exception as e:
                                    print(f"Parse error: {e}")
                            
                            elif "ARDUINO STARTED" in data:
                                print(f"✅ Arduino ready")
                            
                            elif "ERROR" in data:
                                print(f"⚠️ {data}")
            except Exception as e:
                print(f"Serial read error: {e}")
                arduino_connected = False
        time.sleep(0.1)

# Initialize Arduino on startup
init_arduino()

def ask_groq(prompt, system_message="You are a helpful assistant."):
    """Ask Groq API"""
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    
    data = {
        "model": "llama-3.3-70b-versatile",
        "messages": [
            {"role": "system", "content": system_message},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.7,
        "max_tokens": 300
    }
    
    try:
        response = requests.post(GROQ_URL, json=data, headers=headers, timeout=10)
        if response.status_code == 200:
            return response.json()['choices'][0]['message']['content']
        else:
            return None
    except Exception as e:
        print(f"Groq exception: {e}")
        return None

def explain_with_gemini(objects):
    """Use Gemini for object descriptions"""
    if not objects:
        return "I do not see any objects in front of you."
    
    prompt = f"Describe what a blind person would need to know about: {', '.join(objects)}. Be brief and helpful."
    
    payload = {
        "contents": [{"parts": [{"text": prompt}]}]
    }
    
    try:
        response = requests.post(
            f"{GEMINI_URL}?key={GEMINI_API_KEY}",
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=10
        )
        
        if response.status_code == 200:
            return response.json()["candidates"][0]["content"]["parts"][0]["text"]
        else:
            return f"I can see {', '.join(objects)}"
    except:
        return f"I can see {', '.join(objects)}"

def detect_objects(frame):
    """YOLO detection with mode support"""
    if yolo_model is None:
        return []
    
    try:
        # Different confidence thresholds for different modes
        conf_threshold = 0.15 if detection_mode == "rapid" else 0.25
        
        results = yolo_model(frame, conf=conf_threshold, verbose=False)
        detected = []
        
        for r in results:
            for box in r.boxes:
                cls_id = int(box.cls[0])
                label = yolo_model.names[cls_id]
                detected.append(label)
        
        return list(dict.fromkeys(detected))
    except:
        return []

# ==================== AI TEXT EXTRACTION FALLBACK ====================
def extract_text_with_ai(image):
    """Use AI to extract text when Tesseract is not available"""
    try:
        img_byte_arr = io.BytesIO()
        image.save(img_byte_arr, format='JPEG')
        img_byte_arr = img_byte_arr.getvalue()
        image_base64 = base64.b64encode(img_byte_arr).decode("utf-8")
        
        url = "https://api.groq.com/openai/v1/chat/completions"
        
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Please read and extract any text you can see in this image. If there is text, write it exactly as you see it. If there is no text, just say 'No text found in this image'."
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 500
        }
        
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        result = response.json()
        
        if "choices" in result:
            return result["choices"][0]["message"]["content"]
        else:
            return None
    except Exception as e:
        print(f"AI extraction error: {e}")
        return None

# ==================== SOS FUNCTIONS ====================
def send_sms_alert(location, maps_link):
    """Send SMS alert"""
    try:
        if TWILIO_ACCOUNT_SID and TWILIO_ACCOUNT_SID != "your_twilio_sid":
            client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
            
            message = f"🚨 SOS EMERGENCY! The user needs help!\n📍 Location: {location}\n🗺️ Maps: {maps_link}"
            
            for contact in emergency_contacts:
                if contact.get('number') and contact['method'] in ['sms', 'both']:
                    client.messages.create(
                        body=message,
                        from_=TWILIO_PHONE_NUMBER,
                        to=contact['number']
                    )
                    print(f"SMS sent to {contact['name']}")
        
        return True
    except Exception as e:
        print(f"SMS error: {e}")
        return False

def send_email_alert(location, maps_link):
    """Send email alert"""
    try:
        if EMAIL_ADDRESS and EMAIL_ADDRESS != "your_email@gmail.com":
            msg = MIMEMultipart()
            msg['From'] = EMAIL_ADDRESS
            msg['To'] = EMERGENCY_EMAIL
            msg['Subject'] = "🚨 SOS EMERGENCY ALERT - VisionAssist User Needs Help!"
            
            body = f"""
            <h2>🚨 SOS EMERGENCY ALERT</h2>
            <p><strong>The VisionAssist user has triggered an emergency SOS!</strong></p>
            
            <h3>📍 Location Information:</h3>
            <p>Coordinates: {location}</p>
            <p>Google Maps: <a href="{maps_link}">{maps_link}</a></p>
            
            <h3>⏰ Time:</h3>
            <p>{time.strftime('%Y-%m-%d %H:%M:%S')}</p>
            
            <h3>📋 Instructions:</h3>
            <p>Please contact the user immediately or send help to this location.</p>
            
            <hr>
            <p><em>This is an automated emergency message from VisionAssist AI System</em></p>
            """
            
            msg.attach(MIMEText(body, 'html'))
            
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
            server.starttls()
            server.login(EMAIL_ADDRESS, EMAIL_PASSWORD)
            server.send_message(msg)
            server.quit()
            
            print("Email alert sent")
            return True
    except Exception as e:
        print(f"Email error: {e}")
        return False

@app.route('/api/sos/trigger', methods=['POST'])
def trigger_sos():
    """Trigger SOS emergency"""
    global sos_active, sos_timer
    
    try:
        data = request.get_json()
        location = data.get('location', 'Unknown')
        lat = data.get('lat')
        lon = data.get('lon')
        
        sos_active = True
        
        if lat and lon:
            maps_link = f"https://www.google.com/maps?q={lat},{lon}"
        else:
            maps_link = "Location not available"
        
        sms_sent = send_sms_alert(location, maps_link)
        email_sent = send_email_alert(location, maps_link)
        
        address = "Unknown"
        if lat and lon:
            try:
                g = geocoder.osm([lat, lon], method='reverse')
                address = g.address if g.address else "Address not found"
            except:
                pass
        
        sos_timer = threading.Timer(300.0, cancel_sos_auto)
        sos_timer.start()
        
        return jsonify({
            "status": "success",
            "sos_active": True,
            "message": "SOS triggered successfully",
            "alerts": {
                "sms": sms_sent,
                "email": email_sent
            },
            "location": {
                "coordinates": location,
                "address": address,
                "maps_link": maps_link
            }
        })
        
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500

@app.route('/api/sos/cancel', methods=['POST'])
def cancel_sos():
    """Cancel SOS emergency"""
    global sos_active, sos_timer
    
    sos_active = False
    if sos_timer:
        sos_timer.cancel()
        sos_timer = None
    
    return jsonify({
        "status": "success",
        "sos_active": False,
        "message": "SOS cancelled"
    })

def cancel_sos_auto():
    """Auto-cancel SOS after timeout"""
    global sos_active, sos_timer
    sos_active = False
    sos_timer = None
    print("SOS auto-cancelled after 5 minutes")

@app.route('/api/sos/contacts', methods=['GET', 'POST'])
def manage_contacts():
    """Get or update emergency contacts"""
    global emergency_contacts
    
    if request.method == 'GET':
        return jsonify({"contacts": emergency_contacts})
    
    elif request.method == 'POST':
        try:
            data = request.get_json()
            emergency_contacts = data.get('contacts', emergency_contacts)
            
            with open('emergency_contacts.json', 'w') as f:
                json.dump(emergency_contacts, f)
            
            return jsonify({"status": "success", "contacts": emergency_contacts})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

@app.route('/api/sos/status', methods=['GET'])
def sos_status():
    """Get SOS status"""
    return jsonify({
        "sos_active": sos_active,
        "contacts": emergency_contacts
    })

@app.route('/')
def home():
    """Serve the main HTML page"""
    return render_template('index.html')

@app.route('/api/analyze-frame', methods=['POST'])
def analyze_frame():
    """YOLO detection + Gemini description"""
    global latest_objects
    
    try:
        data = request.get_json()
        image_data = data.get('image_data', '')
        
        if ',' in image_data:
            image_data = image_data.split(',')[1]
        
        image_bytes = base64.b64decode(image_data)
        nparr = np.frombuffer(image_bytes, np.uint8)
        frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        
        detected_objects = detect_objects(frame)
        description = explain_with_gemini(detected_objects)
        
        with camera_lock:
            latest_objects = detected_objects
        
        return jsonify({
            "status": "success",
            "detectedObjects": detected_objects,
            "audioDescription": description
        })
        
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500

@app.route('/api/sonar-data', methods=['GET'])
def get_sonar_data():
    """Get sensor data - only front distance displayed to user"""
    return jsonify({
        "connected": arduino_connected,
        "port": arduino_port,
        "distance": front_distance,  # Only front distance shown to user
        "steps": steps,
        # Internal data not sent to frontend
    })

@app.route('/api/detection-mode', methods=['GET', 'POST'])
def handle_detection_mode():
    """Get or set detection mode"""
    global detection_mode
    
    if request.method == 'GET':
        return jsonify({
            "mode": detection_mode
        })
    
    elif request.method == 'POST':
        try:
            data = request.get_json()
            new_mode = data.get('mode', 'normal')
            
            if new_mode in ['normal', 'rapid']:
                detection_mode = new_mode
                return jsonify({
                    "status": "success",
                    "mode": detection_mode
                })
            else:
                return jsonify({"error": "Invalid mode"}), 400
                
        except Exception as e:
            return jsonify({"error": str(e)}), 500

@app.route('/api/arduino/status', methods=['GET'])
def arduino_status():
    """Get Arduino connection status - only front distance shown"""
    return jsonify({
        "connected": arduino_connected,
        "port": arduino_port,
        "distance": front_distance,  # Only front distance shown
        "steps": steps
    })

@app.route('/api/arduino/reconnect', methods=['POST'])
def reconnect_arduino():
    """Force reconnection to Arduino"""
    global arduino, arduino_connected
    
    if arduino and arduino.is_open:
        arduino.close()
    
    success = init_arduino()
    
    return jsonify({
        "success": success,
        "connected": arduino_connected,
        "port": arduino_port,
        "distance": front_distance,
        "steps": steps
    })

@app.route('/api/extract-text', methods=['POST'])
def extract_text():
    """Extract text from document with fallback"""
    try:
        if 'file' not in request.files:
            return jsonify({"error": "No file uploaded"}), 400
        
        file = request.files['file']
        if file.filename == '':
            return jsonify({"error": "No file selected"}), 400
        
        image_bytes = file.read()
        image = Image.open(io.BytesIO(image_bytes))
        
        extracted_text = None
        method_used = "none"
        
        # Try Tesseract if available
        if TESSERACT_AVAILABLE:
            try:
                extracted_text = pytesseract.image_to_string(image)
                if extracted_text and extracted_text.strip():
                    extracted_text = extracted_text.strip()
                    method_used = "tesseract"
                else:
                    extracted_text = None
            except Exception as e:
                print(f"Tesseract error: {e}")
                extracted_text = None
        
        # If Tesseract failed or not available, use AI
        if not extracted_text:
            print("Using AI for text extraction...")
            extracted_text = extract_text_with_ai(image)
            if extracted_text and extracted_text.strip():
                method_used = "ai"
        
        if extracted_text and extracted_text.strip():
            return jsonify({
                "status": "success",
                "text": extracted_text.strip(),
                "method": method_used
            })
        else:
            return jsonify({
                "status": "success",
                "text": "No text could be extracted from this image. Please try a clearer image or use the 'Describe Image' tab.",
                "method": "none"
            })
        
    except Exception as e:
        return jsonify({
            "status": "error", 
            "error": f"Error processing image: {str(e)}"
        }), 500

@app.route('/api/describe-image', methods=['POST'])
def describe_image():
    """Describe uploaded image using Groq"""
    try:
        if 'file' not in request.files:
            return jsonify({"error": "No file uploaded"}), 400
        
        file = request.files['file']
        if file.filename == '':
            return jsonify({"error": "No file selected"}), 400
        
        image_bytes = file.read()
        image_base64 = base64.b64encode(image_bytes).decode("utf-8")
        
        url = "https://api.groq.com/openai/v1/chat/completions"
        
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Describe this image in detail. What do you see? Be helpful for someone who is visually impaired."
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 300
        }
        
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        result = response.json()
        
        if "choices" in result:
            description = result["choices"][0]["message"]["content"]
            return jsonify({
                "status": "success",
                "description": description
            })
        else:
            return jsonify({
                "status": "success",
                "description": "I couldn't generate a description for this image. Please try again."
            })
        
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500

@app.route('/api/explain-text', methods=['POST'])
def explain_text():
    """Explain text using Groq"""
    try:
        data = request.get_json()
        text = data.get('text', '')
        prompt_type = data.get('prompt', 'simple')
        
        if not text or "No text could be extracted" in text:
            return jsonify({
                "status": "success",
                "explanation": "No text was extracted from the image. Please try uploading a clearer image with text or use the 'Describe Image' tab."
            })
        
        if prompt_type == 'simple':
            system_msg = "You are helping a blind person understand text from documents. Use very simple, clear language."
            user_prompt = f"Explain this text in simple words for a blind person:\n\n{text}"
        else:
            system_msg = "You are helping a blind person by summarizing text. Be brief and clear."
            user_prompt = f"Give a brief summary of this text:\n\n{text}"
        
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_prompt}
            ],
            "temperature": 0.7,
            "max_tokens": 300
        }
        
        response = requests.post(GROQ_URL, json=payload, headers=headers, timeout=15)
        
        if response.status_code == 200:
            result = response.json()
            explanation = result['choices'][0]['message']['content']
            return jsonify({
                "status": "success",
                "explanation": explanation
            })
        else:
            return jsonify({
                "status": "success",
                "explanation": f"Here's the text I found: {text[:200]}..."
            })
        
    except Exception as e:
        print(f"Explain error: {e}")
        return jsonify({
            "status": "success",
            "explanation": "I found some text but couldn't explain it. Please try again."
        })

@app.route('/api/voice-ask', methods=['POST'])
def voice_ask():
    """Voice assistant"""
    try:
        data = request.get_json()
        question = data.get('question', '')
        context = data.get('context', '')
        
        if not question:
            return jsonify({"error": "No question"}), 400
        
        if 'sos' in question.lower() or 'help me' in question.lower() or 'emergency' in question.lower():
            return jsonify({
                "status": "success",
                "answer": "I've detected an emergency request. Triggering SOS system.",
                "trigger_sos": True
            })
        
        if context and context != "No objects detected" and "no objects" not in context.lower():
            system_msg = f"The user can see: {context}. Answer briefly and helpfully in 1-2 sentences."
        else:
            system_msg = "You are a helpful assistant for a blind person. Keep answers short and clear in 1-2 sentences."
        
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": question}
            ],
            "temperature": 0.7,
            "max_tokens": 150
        }
        
        response = requests.post(GROQ_URL, json=payload, headers=headers, timeout=10)
        
        if response.status_code == 200:
            result = response.json()
            answer = result['choices'][0]['message']['content']
            return jsonify({"status": "success", "answer": answer, "trigger_sos": False})
        else:
            return jsonify({
                "status": "success",
                "answer": f"I heard you ask: '{question}'",
                "trigger_sos": False
            })
        
    except Exception as e:
        print(f"Voice error: {e}")
        return jsonify({
            "status": "success",
            "answer": f"I heard your question. How can I help?",
            "trigger_sos": False
        })

@app.route('/api/geocode', methods=['POST'])
def geocode():
    """Convert address to coordinates"""
    try:
        data = request.get_json()
        address = data.get('address', '')
        
        url = "https://nominatim.openstreetmap.org/search"
        params = {'q': address, 'format': 'json', 'limit': 1}
        headers = {'User-Agent': 'VisionAssist/1.0'}
        
        response = requests.get(url, params=params, headers=headers)
        data = response.json()
        
        if data:
            return jsonify({
                "lat": float(data[0]['lat']),
                "lon": float(data[0]['lon']),
                "display_name": data[0]['display_name']
            })
        else:
            return jsonify({"error": "Location not found"}), 404
            
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/reverse-geocode', methods=['POST'])
def reverse_geocode():
    """Get address from coordinates"""
    try:
        data = request.get_json()
        lat = data.get('lat')
        lon = data.get('lon')
        
        url = "https://nominatim.openstreetmap.org/reverse"
        params = {'lat': lat, 'lon': lon, 'format': 'json'}
        headers = {'User-Agent': 'VisionAssist/1.0'}
        
        response = requests.get(url, params=params, headers=headers)
        data = response.json()
        
        return jsonify({"address": data.get('display_name', 'Unknown')})
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/favicon.ico')
def favicon():
    return '', 204

def cleanup():
    """Cleanup function"""
    global sonar_active, arduino, sos_active, sos_timer
    sonar_active = False
    sos_active = False
    if sos_timer:
        sos_timer.cancel()
    time.sleep(0.5)
    if arduino and arduino.is_open:
        arduino.close()
        print("🔌 Arduino connection closed")

atexit.register(cleanup)

if __name__ == '__main__':
    print("="*70)
    print("🌟 VISIONASSIST AI - DUAL SENSOR (INTERNAL ONLY)")
    print("="*70)
    
    print("\n✅ WORKING FEATURES:")
    print("  • Camera & Object Detection")
    print("  • GPS Navigation")
    print("  • Document Reader with Image Description")
    print("  • Voice Assistant")
    print("  • DUAL SONAR SENSORS (Second sensor internal only)")
    print("  • BLIND MODE - Single/Double Tap")
    print("  • DETECTION MODES - Normal/Rapid (Toggle)")
    print("  • SOS Emergency with SMS/Email")
    
    print(f"\n📝 Text Extraction: {'✅ Tesseract OCR' if TESSERACT_AVAILABLE else '✅ AI-Powered'}")
    
    if arduino_connected:
        print(f"\n📡 Arduino Status: CONNECTED on {arduino_port}")
        print(f"📊 Displayed Distance: {front_distance} cm")
        print(f"📊 Steps: {steps}")
        print(f"📊 Internal Ground: {ground_distance} cm [{ground_status}]")
    else:
        print(f"\n📡 Arduino Status: NOT CONNECTED on {arduino_port}")
        print("   ⚠️ Running in DEMO MODE")
    
    print(f"\n🎯 Detection Mode: {detection_mode.upper()}")
    print("\n📡 Server: http://localhost:5000")
    print("="*70)
    
    if not os.path.exists('templates'):
        os.makedirs('templates')
        print("📁 Created 'templates' folder")
    
    app.run(debug=False, host='0.0.0.0', port=5000)