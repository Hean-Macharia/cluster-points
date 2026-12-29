from flask import Flask, render_template, request, jsonify, send_from_directory, session, send_file, redirect, Response, url_for
from datetime import datetime, timedelta
import math
import json
import os
import re
import uuid
import requests
import base64
import random
import io
from functools import wraps 
from pymongo import MongoClient
from dotenv import load_dotenv
from reportlab.lib.pagesizes import letter, A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import tempfile
import time
import logging
import traceback
import threading
import smtplib
import ssl
import mimetypes
import hashlib
import hmac
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from html import escape as html_escape
from bson.binary import Binary
from email.message import EmailMessage

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

app = Flask(__name__)

# Configuration
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-secret-key-change-this')
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=24)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size
PUBLIC_BASE_URL = os.getenv('PUBLIC_BASE_URL', 'https://clusterpoints.studentsplacement.co.ke').rstrip('/')

# MongoDB Configuration
db = None
try:
    mongo_client = MongoClient(os.getenv('MONGODB_URI'), serverSelectionTimeoutMS=5000)
    mongo_client.server_info()
    db = mongo_client[os.getenv('DATABASE_NAME', 'kcse_calculator')]
    print("✅ MongoDB connected successfully!")
    users_collection = db['users']
    payments_collection = db['payments']
    results_collection = db['results']
    pdfs_collection = db['pdfs']
    
    users_collection.create_index('kcse_index')
    users_collection.create_index('email')
    payments_collection.create_index('mpesa_request_id')
    payments_collection.create_index('user_id')
    results_collection.create_index('user_id')
    
except Exception as e:
    print(f"❌ MongoDB connection failed: {e}")
    class DummyCollection:
        def find_one(self, *args, **kwargs):
            return None
        def insert_one(self, *args, **kwargs):
            class DummyResult:
                inserted_id = str(uuid.uuid4())
            return DummyResult()
        def update_one(self, *args, **kwargs):
            return None
        def update_many(self, *args, **kwargs):
            return None
        def find(self, *args, **kwargs):
            return []
        def delete_one(self, *args, **kwargs):
            return None
        def delete_many(self, *args, **kwargs):
            return None
        def count_documents(self, *args, **kwargs):
            return 0
        def create_index(self, *args, **kwargs):
            return None
    
    db = None
    users_collection = payments_collection = results_collection = pdfs_collection = DummyCollection()

# Background thread for retrying unmatched callbacks
def process_unmatched_callbacks():
    while True:
        try:
            time.sleep(60)
            if db is not None:
                try:
                    unmatched = db.unmatched_callbacks.find({
                        'status': 'unmatched',
                        'received_at': {'$gt': datetime.now() - timedelta(hours=24)}
                    })
                    for callback in unmatched:
                        print(f"🔄 Retrying unmatched callback: {callback.get('callback_id')}")
                        checkout_id = callback.get('checkout_request_id')
                        payment = None
                        if checkout_id:
                            payment = payments_collection.find_one({'mpesa_request_id': checkout_id})
                        if payment:
                            result_code = callback.get('result_code')
                            result_desc = callback.get('result_desc', 'Payment result received')
                            callback_data = callback.get('full_data') or {}
                            stk_callback = callback_data.get('Body', {}).get('stkCallback', callback_data.get('stkCallback', {}))
                            metadata = stk_callback.get('CallbackMetadata') or {}
                            items = metadata.get('Item', []) if isinstance(metadata, dict) else []
                            payment_details = {item.get('Name'): item.get('Value') for item in items
                                               if isinstance(item, dict) and item.get('Name')}
                            if str(result_code) == '0' and payment_details.get('MpesaReceiptNumber'):
                                payments_collection.update_one(
                                    {'_id': payment['_id']},
                                    {'$set': {
                                        'status': 'completed',
                                        'mpesa_receipt': payment_details['MpesaReceiptNumber'],
                                        'amount': payment_details.get('Amount', payment.get('amount', PAYMENT_AMOUNT)),
                                        'transaction_date': str(payment_details.get('TransactionDate', '')),
                                        'phone_number': str(payment_details.get('PhoneNumber', payment.get('phone_number', ''))),
                                        'result_code': 0,
                                        'result_desc': result_desc,
                                        'callback_received_at': callback.get('received_at', datetime.now())
                                    }}
                                )
                                users_collection.update_one(
                                    {'user_id': payment['user_id']},
                                    {'$set': {
                                        'payment_status': 'completed',
                                        'payment_date': datetime.now(),
                                        'payment_receipt': payment_details['MpesaReceiptNumber']
                                    }}
                                )
                                print(f"✅ Successfully processed unmatched callback for {payment['user_id']}")
                                db.unmatched_callbacks.update_one(
                                    {'_id': callback['_id']},
                                    {'$set': {'status': 'processed', 'processed_at': datetime.now()}}
                                )
                            elif str(result_code) == '0':
                                db.unmatched_callbacks.update_one(
                                    {'_id': callback['_id']},
                                    {'$set': {'status': 'needs_receipt', 'review_note': 'Successful callback had no M-Pesa receipt metadata.'}}
                                )
                            else:
                                payments_collection.update_one(
                                    {'_id': payment['_id']},
                                    {'$set': {'status': 'failed', 'result_code': result_code,
                                              'result_desc': result_desc, 'updated_at': datetime.now()}}
                                )
                                db.unmatched_callbacks.update_one(
                                    {'_id': callback['_id']},
                                    {'$set': {'status': 'processed', 'processed_at': datetime.now()}}
                                )
                except Exception as e:
                    print(f"Error processing unmatched callbacks: {e}")
        except Exception as e:
            print(f"Error in callback retry thread: {e}")

if db is not None:
    retry_thread = threading.Thread(target=process_unmatched_callbacks, daemon=True)
    retry_thread.start()
    print("✅ Callback retry thread started")

# M-Pesa Configuration
MPESA_CONFIG = {
    'consumer_key': os.getenv('MPESA_CONSUMER_KEY'),
    'consumer_secret': os.getenv('MPESA_CONSUMER_SECRET'),
    'business_shortcode': os.getenv('MPESA_BUSINESS_SHORTCODE'),
    'passkey': os.getenv('MPESA_PASSKEY'),
    'callback_url': os.getenv('MPESA_CALLBACK_URL'),
    'environment': os.getenv('MPESA_ENVIRONMENT', 'production')
}

MPESA_STATUS_CONFIG = {
    'initiator': os.getenv('MPESA_TRANSACTION_STATUS_INITIATOR') or os.getenv('MPESA_STATUS_INITIATOR'),
    'security_credential': os.getenv('MPESA_TRANSACTION_STATUS_SECURITY_CREDENTIAL') or os.getenv('MPESA_STATUS_SECURITY_CREDENTIAL'),
    'identifier_type': os.getenv('MPESA_TRANSACTION_STATUS_IDENTIFIER_TYPE') or os.getenv('MPESA_STATUS_IDENTIFIER_TYPE', '4'),
    'party_a': os.getenv('MPESA_TRANSACTION_STATUS_PARTY_A') or os.getenv('MPESA_STATUS_PARTY_A') or os.getenv('MPESA_BUSINESS_SHORTCODE'),
    'result_url': os.getenv('MPESA_TRANSACTION_STATUS_RESULTS_URL') or os.getenv('MPESA_TRANSACTION_STATUS_RESULT_URL') or os.getenv('MPESA_STATUS_RESULT_URL'),
    'timeout_url': os.getenv('MPESA_TRANSACTION_STATUS_TIMEOUT_URL') or os.getenv('MPESA_STATUS_TIMEOUT_URL')
}

def mpesa_status_is_configured():
    return all(MPESA_STATUS_CONFIG.values())

def mpesa_status_callback_token(issue_id):
    message = f'mpesa-transaction-status-result-v1:{issue_id}'.encode('utf-8')
    return hmac.new(str(app.secret_key).encode('utf-8'), message, hashlib.sha256).hexdigest()

def secure_callback_url(url, issue_id):
    parts = urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError('Safaricom callback URLs must use HTTPS.')
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query['callback_issue_id'] = issue_id
    query['callback_token'] = mpesa_status_callback_token(issue_id)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

def request_mpesa_transaction_status(receipt, issue_id):
    """Submit an async Safaricom receipt check; access waits for protected results callback."""
    if not mpesa_status_is_configured():
        return {'accepted': False, 'error': 'M-Pesa Transaction Status settings are incomplete.'}
    base = 'https://sandbox.safaricom.co.ke' if MPESA_CONFIG['environment'] == 'sandbox' else 'https://api.safaricom.co.ke'
    payload = {
        'Initiator': MPESA_STATUS_CONFIG['initiator'],
        'SecurityCredential': MPESA_STATUS_CONFIG['security_credential'],
        'CommandID': 'TransactionStatusQuery',
        'TransactionID': receipt,
        'PartyA': MPESA_STATUS_CONFIG['party_a'],
        'IdentifierType': MPESA_STATUS_CONFIG['identifier_type'],
        'ResultURL': secure_callback_url(MPESA_STATUS_CONFIG['result_url'], issue_id),
        'QueueTimeOutURL': secure_callback_url(MPESA_STATUS_CONFIG['timeout_url'], issue_id),
        'Remarks': 'Verify cluster calculator payment',
        'Occasion': issue_id[:20]
    }
    token = generate_access_token()
    response = requests.post(
        f'{base}/mpesa/transactionstatus/v1/query', json=payload,
        headers={'Authorization': f'Bearer {token}'}, timeout=25
    )
    response.raise_for_status()
    result = response.json()
    if str(result.get('ResponseCode')) != '0':
        return {'accepted': False, 'error': result.get('ResponseDescription') or result.get('errorMessage') or 'Safaricom did not accept the status query.'}
    if not (result.get('ConversationID') or result.get('OriginatorConversationID')):
        return {'accepted': False, 'error': 'Safaricom accepted the query without a correlatable conversation ID.'}
    return {'accepted': True, 'conversation_id': result.get('ConversationID'),
            'originator_conversation_id': result.get('OriginatorConversationID')}


# Payment settings
PAYMENT_AMOUNT = int(os.getenv('PAYMENT_AMOUNT', 100))
PAYMENT_PURPOSE = os.getenv('PAYMENT_PURPOSE', 'KCSE Cluster Points Calculation')

# Shared KUCCPS portal subject rules and grade-based estimates
from kuccps_clusters import (SUBJECTS, CLUSTERS, CALCULATION_VERSION, ESTIMATE_ADJUSTMENT,
                             EXAMPLE_ENTRY_GRADES, calculate_all_clusters, get_aggregate_points)

def validate_kcse_index(kcse_index):
    pattern = r'^\d{11}/\d{4}$'
    if re.match(pattern, kcse_index):
        index_part, year_part = kcse_index.split('/')
        year = int(year_part)
        current_year = datetime.now().year
        if 1980 <= year <= current_year + 1:
            return True, "Valid KCSE index"
    return False, "Invalid KCSE index format. Use: 12345678912/2024"

def normalize_payment_account(account_number):
    return re.sub(r'\s+', '', str(account_number or '')).upper()

def validate_payment_account(account_number):
    normalized = normalize_payment_account(account_number)
    if re.fullmatch(r'[A-Z0-9][A-Z0-9/._-]{5,31}', normalized):
        return True, normalized
    return False, 'Enter the Paybill account number exactly as shown in the M-Pesa message.'

def validate_phone_number(phone):
    phone = str(phone).strip().replace(' ', '').replace('-', '').replace('+', '')
    
    if phone.startswith('254') and len(phone) == 12:
        return True, phone
    elif phone.startswith('07') or phone.startswith('01'):
        if len(phone) == 10:
            return True, '254' + phone[1:]
    elif phone.startswith('7') and len(phone) == 9:
        return True, '254' + phone
    
    return False, "Invalid phone number. Use format: 0712345678 or 254712345678"

def generate_access_token():
    try:
        if MPESA_CONFIG['environment'] == 'sandbox':
            url = 'https://sandbox.safaricom.co.ke/oauth/v1/generate?grant_type=client_credentials'
        else:
            url = 'https://api.safaricom.co.ke/oauth/v1/generate?grant_type=client_credentials'
        
        response = requests.get(
            url,
            auth=(MPESA_CONFIG['consumer_key'], MPESA_CONFIG['consumer_secret']),
            timeout=30
        )
        
        if response.status_code == 200:
            data = response.json()
            return data['access_token']
        else:
            raise Exception(f"Failed to get access token: {response.text}")
    except Exception as e:
        logger.error(f"Access token generation error: {str(e)}")
        raise

def initiate_stk_push(phone_number, amount, account_reference, transaction_desc):
    try:
        access_token = generate_access_token()
        
        if MPESA_CONFIG['environment'] == 'sandbox':
            url = 'https://sandbox.safaricom.co.ke/mpesa/stkpush/v1/processrequest'
        else:
            url = 'https://api.safaricom.co.ke/mpesa/stkpush/v1/processrequest'
        
        timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
        password_str = f"{MPESA_CONFIG['business_shortcode']}{MPESA_CONFIG['passkey']}{timestamp}"
        password = base64.b64encode(password_str.encode()).decode()
        
        payload = {
            "BusinessShortCode": MPESA_CONFIG['business_shortcode'],
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline",
            "Amount": amount,
            "PartyA": phone_number,
            "PartyB": MPESA_CONFIG['business_shortcode'],
            "PhoneNumber": phone_number,
            "CallBackURL": MPESA_CONFIG['callback_url'],
            "AccountReference": account_reference[:12],
            "TransactionDesc": transaction_desc[:13]
        }
        
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        response_data = response.json()
        return response_data
        
    except Exception as e:
        logger.error(f"STK Push error: {str(e)}")
        raise

# ===== UNIFIED CALLBACK HANDLER =====

def process_callback_data(raw_data, request_path):
    """Unified callback processing logic"""
    try:
        print("=" * 80)
        print(f"📞 M-PESA CALLBACK RECEIVED at {datetime.now().isoformat()}")
        print(f"Path: {request_path}")
        print(f"Raw data length: {len(raw_data)}")
        print(f"Raw data: {raw_data[:500]}")
        
        callback_id = str(uuid.uuid4())
        if db is not None:
            db.raw_callbacks.insert_one({
                'callback_id': callback_id,
                'raw_data': raw_data,
                'headers': dict(request.headers) if hasattr(request, 'headers') else {},
                'path': request_path,
                'received_at': datetime.now(),
                'processed': False
            })
            print(f"✅ Raw callback saved with ID: {callback_id}")
        
        # Parse JSON with multiple methods
        data = None
        
        try:
            data = json.loads(raw_data) if raw_data else None
            if data:
                print("✅ Parsed JSON successfully (method 1)")
        except:
            pass
        
        if not data:
            try:
                import re
                json_match = re.search(r'\{.*\}', raw_data, re.DOTALL)
                if json_match:
                    data = json.loads(json_match.group())
                    print("✅ Parsed JSON after cleaning (method 2)")
            except:
                pass
        
        if not data:
            print("❌ Could not parse callback data")
            return None
        
        callback_data = None
        if 'Body' in data and 'stkCallback' in data['Body']:
            callback_data = data['Body']['stkCallback']
        elif 'stkCallback' in data:
            callback_data = data['stkCallback']
        
        if not callback_data:
            print("❌ Could not extract stkCallback from data")
            return None
        
        checkout_id = callback_data.get('CheckoutRequestID')
        merchant_id = callback_data.get('MerchantRequestID')
        result_code = callback_data.get('ResultCode')
        result_desc = callback_data.get('ResultDesc')
        
        print(f"\n📋 Callback Details:")
        print(f"  CheckoutRequestID: {checkout_id}")
        print(f"  MerchantRequestID: {merchant_id}")
        print(f"  ResultCode: {result_code}")
        print(f"  ResultDesc: {result_desc}")
        
        if not checkout_id and not merchant_id:
            return None
        
        payment_record = None
        
        if checkout_id:
            payment_record = payments_collection.find_one({
                '$or': [
                    {'mpesa_request_id': checkout_id},
                    {'checkout_request_id': checkout_id}
                ]
            })
            if payment_record:
                print(f"✅ Found payment by CheckoutRequestID: {checkout_id}")
        
        if not payment_record and merchant_id:
            payment_record = payments_collection.find_one({
                'merchant_request_id': merchant_id
            })
            if payment_record:
                print(f"✅ Found payment by MerchantRequestID: {merchant_id}")
        
        if not payment_record and callback_data.get('CallbackMetadata'):
            metadata = callback_data.get('CallbackMetadata', {})
            items = metadata.get('Item', [])
            for item in items:
                if item.get('Name') == 'PhoneNumber':
                    phone = item.get('Value', '')
                    payment_record = payments_collection.find_one({
                        'phone_number': {'$regex': phone[-9:]},
                        'status': 'pending'
                    }, sort=[('created_at', -1)])
                    if payment_record:
                        print(f"✅ Found payment by PhoneNumber: {phone}")
                        break
        
        if not payment_record:
            print(f"⚠️ Payment record not found for {checkout_id or merchant_id}")
            if db is not None:
                db.unmatched_callbacks.insert_one({
                    'callback_id': callback_id,
                    'checkout_request_id': checkout_id,
                    'merchant_request_id': merchant_id,
                    'result_code': result_code,
                    'result_desc': result_desc,
                    'full_data': data,
                    'raw_data': raw_data[:1000],
                    'received_at': datetime.now(),
                    'status': 'unmatched'
                })
            return None
        
        print(f"✅ Found payment for user: {payment_record['user_id']}")
        
        if result_code == 0:
            print("💰 Processing successful payment...")
            
            metadata = callback_data.get('CallbackMetadata', {})
            items = metadata.get('Item', []) if isinstance(metadata, dict) else []
            
            payment_details = {}
            for item in items:
                if isinstance(item, dict):
                    if 'Name' in item and 'Value' in item:
                        payment_details[item['Name']] = item['Value']
            
            receipt = payment_details.get('MpesaReceiptNumber', '')
            transaction_date = str(payment_details.get('TransactionDate', ''))
            phone = str(payment_details.get('PhoneNumber', ''))
            amount = payment_details.get('Amount', PAYMENT_AMOUNT)

            if not receipt:
                payments_collection.update_one(
                    {'_id': payment_record['_id']},
                    {'$set': {
                        'status': 'needs_receipt', 'result_code': result_code,
                        'result_desc': result_desc, 'callback_received_at': datetime.now(),
                        'updated_at': datetime.now()
                    }}
                )
                if db is not None:
                    db.unmatched_callbacks.insert_one({
                        'callback_id': callback_id, 'checkout_request_id': checkout_id,
                        'merchant_request_id': merchant_id, 'result_code': result_code,
                        'result_desc': result_desc, 'full_data': data,
                        'raw_data': raw_data[:1000], 'received_at': datetime.now(),
                        'status': 'unmatched', 'review_note': 'Successful callback omitted receipt metadata.'
                    })
                return None
            
            print(f"💰 Payment Details:")
            print(f"  Receipt: {receipt}")
            print(f"  Date: {transaction_date}")
            print(f"  Phone: {phone}")
            print(f"  Amount: {amount}")
            
            payments_collection.update_one(
                {'_id': payment_record['_id']},
                {'$set': {
                    'status': 'completed',
                    'result_code': result_code,
                    'result_desc': result_desc,
                    'mpesa_receipt': receipt,
                    'transaction_date': transaction_date,
                    'phone_number': phone or payment_record.get('phone_number'),
                    'amount': amount,
                    'callback_received_at': datetime.now(),
                    'callback_id': callback_id,
                    'callback_path': request_path,
                    'updated_at': datetime.now()
                }}
            )
            print(f"✅ Payment record updated")
            
            users_collection.update_one(
                {'user_id': payment_record['user_id']},
                {'$set': {
                    'payment_status': 'completed',
                    'payment_date': datetime.now(),
                    'payment_receipt': receipt,
                    'mpesa_phone': phone,
                    'updated_at': datetime.now()
                }}
            )
            print(f"✅ User {payment_record['user_id']} updated")
            
            if db is not None:
                db.raw_callbacks.update_one(
                    {'callback_id': callback_id},
                    {'$set': {
                        'processed': True,
                        'processed_at': datetime.now(),
                        'payment_id': str(payment_record['_id']),
                        'user_id': payment_record['user_id'],
                        'receipt': receipt
                    }}
                )
            
            print(f"🎉 PAYMENT COMPLETED SUCCESSFULLY!")
            print(f"   User: {payment_record['user_id']}")
            print(f"   Receipt: {receipt}")
            return payment_record
            
        else:
            print(f"❌ Payment failed: {result_desc}")
            
            payments_collection.update_one(
                {'_id': payment_record['_id']},
                {'$set': {
                    'status': 'failed',
                    'result_code': result_code,
                    'result_desc': result_desc,
                    'callback_received_at': datetime.now(),
                    'updated_at': datetime.now()
                }}
            )
            
            if db is not None:
                db.raw_callbacks.update_one(
                    {'callback_id': callback_id},
                    {'$set': {
                        'processed': True,
                        'processed_at': datetime.now(),
                        'status': 'failed',
                        'result_desc': result_desc
                    }}
                )
            return None
            
    except Exception as e:
        print(f"❌ Callback processing error: {str(e)}")
        traceback.print_exc()
        return None

# ===== CALLBACK ROUTES =====

@app.route('/mpesa/callback', methods=['POST'])
def mpesa_callback_main():
    try:
        raw_data = request.get_data(as_text=True)
        result = process_callback_data(raw_data, '/mpesa/callback')
        if result:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Success'})
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})
    except Exception as e:
        print(f"❌ Error in /mpesa/callback: {e}")
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})

@app.route('/callback', methods=['POST'])
def callback_original():
    try:
        raw_data = request.get_data(as_text=True)
        result = process_callback_data(raw_data, '/callback')
        if result:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Success'})
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})
    except Exception as e:
        print(f"❌ Error in /callback: {e}")
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})

@app.route('/mpesa-callback', methods=['POST'])
def mpesa_callback_hyphen():
    try:
        raw_data = request.get_data(as_text=True)
        result = process_callback_data(raw_data, '/mpesa-callback')
        if result:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Success'})
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})
    except Exception as e:
        print(f"❌ Error in /mpesa-callback: {e}")
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})

@app.route('/lnm/result', methods=['POST'])
def lipa_na_mpesa_callback():
    try:
        raw_data = request.get_data(as_text=True)
        result = process_callback_data(raw_data, '/lnm/result')
        if result:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Success'})
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})
    except Exception as e:
        print(f"❌ Error in /lnm/result: {e}")
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Received'})

# ===== MAIN ROUTES =====

@app.route('/')
def index():
    guide_links = []
    for cluster_id, cluster in CLUSTERS.items():
        slug = re.sub(r'[^a-z0-9]+', '-', cluster['description'].lower()).strip('-')
        guide_links.append({'id': cluster_id, 'name': cluster['description'],
                            'url': f'/guides/kuccps-cluster-{cluster_id}-{slug}'})
    return render_template('index.html', guide_links=guide_links, public_base_url=PUBLIC_BASE_URL)

@app.route('/guides/kuccps-cluster-<int:cluster_id>-<slug>')
def cluster_guide(cluster_id, slug):
    cluster = CLUSTERS.get(cluster_id)
    if not cluster:
        return Response('Cluster guide not found', status=404, mimetype='text/plain')
    expected_slug = re.sub(r'[^a-z0-9]+', '-', cluster['description'].lower()).strip('-')
    if slug != expected_slug:
        return redirect(url_for('cluster_guide', cluster_id=cluster_id, slug=expected_slug), code=301)
    subject_labels = {
        'ENG': 'English', 'KIS': 'Kiswahili', 'KSL': 'Kenya Sign Language',
        'MATA': 'Mathematics A', 'MATB': 'Mathematics B', 'BIO': 'Biology',
        'PHY': 'Physics', 'CHE': 'Chemistry', 'GSC': 'General Science',
        'HAG': 'History', 'GEO': 'Geography', 'CRE': 'CRE', 'IRE': 'IRE',
        'HRE': 'HRE', 'HSC': 'Home Science', 'ARD': 'Art and Design',
        'AGR': 'Agriculture', 'WW': 'Woodwork', 'MW': 'Metalwork',
        'BC': 'Building Construction', 'PM': 'Power Mechanics',
        'ECT': 'Electricity and Electronics', 'DRD': 'Drawing and Design',
        'AVT': 'Aviation', 'CMP': 'Computer Studies', 'FRE': 'French',
        'GER': 'German', 'ARB': 'Arabic', 'MUC': 'Music', 'BST': 'Business Studies'
    }
    slots = [[{'code': code, 'label': subject_labels.get(code, code)} for code in slot]
             for slot in cluster['slots']]
    return render_template(
        'cluster_guide.html', cluster_id=cluster_id, cluster=cluster, slots=slots,
        slug=expected_slug, entry_grades=EXAMPLE_ENTRY_GRADES[cluster_id],
        canonical=PUBLIC_BASE_URL + request.path, public_base_url=PUBLIC_BASE_URL
    )

@app.route('/sitemap.xml')
def sitemap():
    pages = [PUBLIC_BASE_URL + '/']
    for cluster_id, cluster in CLUSTERS.items():
        slug = re.sub(r'[^a-z0-9]+', '-', cluster['description'].lower()).strip('-')
        pages.append(PUBLIC_BASE_URL + f'/guides/kuccps-cluster-{cluster_id}-{slug}')
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
        f'<url><loc>{url}</loc></url>' for url in pages) + '</urlset>'
    return Response(xml, mimetype='application/xml')

@app.route('/robots.txt')
def robots():
    return Response('User-agent: *\nAllow: /\nDisallow: /admin/\nSitemap: ' +
                    PUBLIC_BASE_URL + '/sitemap.xml\n', mimetype='text/plain')

@app.route('/static/<path:filename>')
def serve_static(filename):
    return send_from_directory('static', filename)

@app.route('/health')
def health():
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.now().isoformat(),
        'mongo_connected': db is not None,
        'environment': MPESA_CONFIG['environment'],
        'callback_url': MPESA_CONFIG['callback_url']
    })

@app.route('/test-callback', methods=['GET', 'POST'])
def test_callback():
    if request.method == 'POST':
        logger.info(f"Test POST received: {request.get_json()}")
    return jsonify({
        'status': 'ok',
        'message': 'Callback endpoint is reachable',
        'timestamp': datetime.now().isoformat(),
        'method': request.method
    })

@app.route('/register', methods=['POST'])
def register():
    try:
        data = request.json
        
        kcse_index = data.get('kcse_index', '').strip()
        email = data.get('email', '').strip().lower()
        phone_number = data.get('phone_number', '').strip()
        
        logger.info(f"Registration attempt - Index: {kcse_index}, Email: {email}")
        
        is_valid_index, index_msg = validate_kcse_index(kcse_index)
        if not is_valid_index:
            return jsonify({'success': False, 'error': index_msg}), 400
        
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
            return jsonify({'success': False, 'error': 'Invalid email address'}), 400
        
        is_valid_phone, formatted_phone = validate_phone_number(phone_number)
        if not is_valid_phone:
            return jsonify({'success': False, 'error': formatted_phone}), 400
        
        manual_user = users_collection.find_one({
            '$or': [{'kcse_index': kcse_index}, {'email': email}],
            'manual_activation': True,
            'manual_expired': {'$ne': True},
            'manual_used': {'$ne': True}
        })
        
        if manual_user:
            activated_at = manual_user.get('activated_at')
            if activated_at and (datetime.now() - activated_at).days <= 30:
                session['user_id'] = manual_user['user_id']
                session['kcse_index'] = kcse_index
                session['email'] = email
                return jsonify({
                    'success': True,
                    'message': 'Manual payment verified',
                    'user_id': manual_user['user_id'],
                    'can_calculate': True,
                    'payment_method': 'manual'
                })
        
        existing_user = users_collection.find_one({
            '$or': [{'kcse_index': kcse_index}, {'email': email}]
        })
        
        user_id = None
        
        if existing_user:
            user_id = existing_user['user_id']
            if existing_user.get('payment_status') == 'completed':
                session['user_id'] = user_id
                session['kcse_index'] = kcse_index
                session['email'] = email
                return jsonify({
                    'success': True,
                    'message': 'User already registered and paid',
                    'user_id': user_id,
                    'can_calculate': True,
                    'payment_method': 'mpesa'
                })
            else:
                users_collection.update_one(
                    {'user_id': user_id},
                    {'$set': {'phone_number': formatted_phone, 'updated_at': datetime.now()}}
                )
        else:
            user_id = str(uuid.uuid4())
            user_data = {
                'user_id': user_id,
                'kcse_index': kcse_index,
                'email': email,
                'phone_number': formatted_phone,
                'created_at': datetime.now(),
                'payment_status': 'pending',
                'last_login': datetime.now(),
                'manual_activation': False
            }
            users_collection.insert_one(user_data)
        
        session['user_id'] = user_id
        session['kcse_index'] = kcse_index
        session['email'] = email
        
        is_local = request.host_url and ('localhost' in request.host_url or '127.0.0.1' in request.host_url)
        
        if is_local or not MPESA_CONFIG['consumer_key']:
            checkout_request_id = f'SIM_{user_id}_{int(time.time())}'
            mpesa_receipt = f'SIM{random.randint(100000, 999999)}'
            
            payment_data = {
                'transaction_id': str(uuid.uuid4()),
                'user_id': user_id,
                'kcse_index': kcse_index,
                'phone_number': formatted_phone,
                'amount': PAYMENT_AMOUNT,
                'mpesa_request_id': checkout_request_id,
                'status': 'completed',
                'mpesa_receipt': mpesa_receipt,
                'created_at': datetime.now(),
                'simulated': True
            }
            payments_collection.insert_one(payment_data)
            
            users_collection.update_one(
                {'user_id': user_id},
                {'$set': {'payment_status': 'completed', 'payment_receipt': mpesa_receipt}}
            )
            
            return jsonify({
                'success': True,
                'message': 'Registration successful (Test Mode)',
                'user_id': user_id,
                'can_calculate': True,
                'simulation_mode': True
            })
        
        payment_response = initiate_stk_push(
            phone_number=formatted_phone,
            amount=PAYMENT_AMOUNT,
            account_reference=kcse_index,
            transaction_desc=PAYMENT_PURPOSE
        )
        
        if payment_response.get('ResponseCode') == '0':
            payment_data = {
                'transaction_id': str(uuid.uuid4()),
                'user_id': user_id,
                'kcse_index': kcse_index,
                'phone_number': formatted_phone,
                'amount': PAYMENT_AMOUNT,
                'mpesa_request_id': payment_response.get('CheckoutRequestID'),
                'merchant_request_id': payment_response.get('MerchantRequestID'),
                'status': 'pending',
                'created_at': datetime.now()
            }
            payments_collection.insert_one(payment_data)
            
            users_collection.update_one(
                {'user_id': user_id},
                {'$set': {'checkout_request_id': payment_response.get('CheckoutRequestID')}}
            )
            
            return jsonify({
                'success': True,
                'message': 'Payment initiated successfully',
                'user_id': user_id,
                'checkout_request_id': payment_response.get('CheckoutRequestID'),
                'can_calculate': False
            })
        else:
            return jsonify({
                'success': False,
                'error': payment_response.get('ResponseDescription', 'Payment initiation failed')
            }), 400
            
    except Exception as e:
        logger.error(f"Registration error: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/check-payment-status/<checkout_id>')
def check_payment_status(checkout_id):
    try:
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Sign in to check this payment.'}), 401
        payment = payments_collection.find_one({
            'mpesa_request_id': checkout_id,
            'user_id': session['user_id']
        })
        if not payment:
            return jsonify({'success': False, 'error': 'Payment not found for this account.'}), 404
        if payment.get('status') == 'completed':
            return jsonify({'success': True, 'status': 'completed', 'can_calculate': True,
                            'mpesa_receipt': payment.get('mpesa_receipt')})

        access_token = generate_access_token()
        base_url = 'https://sandbox.safaricom.co.ke' if MPESA_CONFIG['environment'] == 'sandbox' else 'https://api.safaricom.co.ke'
        url = f'{base_url}/mpesa/stkpushquery/v1/query'
        
        timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
        password_str = f"{MPESA_CONFIG['business_shortcode']}{MPESA_CONFIG['passkey']}{timestamp}"
        password = base64.b64encode(password_str.encode()).decode()
        
        payload = {
            "BusinessShortCode": MPESA_CONFIG['business_shortcode'],
            "Password": password,
            "Timestamp": timestamp,
            "CheckoutRequestID": checkout_id
        }
        
        headers = {'Authorization': f'Bearer {access_token}'}
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        result = response.json()
        
        if str(result.get('ResultCode')) == '0':
            payments_collection.update_one(
                {'mpesa_request_id': checkout_id, 'user_id': session['user_id'], 'status': {'$ne': 'completed'}},
                {'$set': {'status': 'completed', 'mpesa_response': result}}
            )
            users_collection.update_one(
                {'user_id': session['user_id'], 'checkout_request_id': checkout_id},
                {'$set': {'payment_status': 'completed'}}
            )
            return jsonify({'success': True, 'status': 'completed', 'can_calculate': True,
                            'mpesa_receipt': payment.get('mpesa_receipt')})
        
        return jsonify({'status': 'pending', 'message': result.get('ResultDesc')})
        
    except Exception as e:
        return jsonify({'status': 'error', 'error': str(e)}), 500

@app.route('/check_payment/<checkout_request_id>')
def check_payment(checkout_request_id):
    try:
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        
        payment = payments_collection.find_one({
            'mpesa_request_id': checkout_request_id,
            'user_id': session['user_id']
        })
        
        if not payment:
            return jsonify({'success': False, 'error': 'Payment not found'}), 404
        
        if payment['status'] == 'completed':
            users_collection.update_one(
                {'user_id': session['user_id']},
                {'$set': {'payment_status': 'completed'}}
            )
            
            return jsonify({
                'success': True,
                'status': 'completed',
                'can_calculate': True,
                'mpesa_receipt': payment.get('mpesa_receipt', 'N/A')
            })
        
        return jsonify({
            'success': True,
            'status': payment['status'],
            'can_calculate': False
        })
        
    except Exception as e:
        logger.error(f"Check payment error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/calculate', methods=['POST'])
def calculate():
    try:
        if 'user_id' not in session:
            return jsonify({
                'success': False,
                'error': 'Payment required',
                'redirect': True
            }), 402
        
        user = users_collection.find_one({'user_id': session['user_id']})
        
        if not user or user.get('payment_status') != 'completed':
            return jsonify({
                'success': False,
                'error': 'Payment required',
                'redirect': True
            }), 402
        
        data = request.json if request.is_json else request.form.to_dict()
        
        grades = {}
        subject_fields = list(SUBJECTS.values())
        # Accept saved forms from the previous version.
        if 'mathematics_a' not in data and 'mathematics' in data:
            data = dict(data)
            data['mathematics_a'] = data['mathematics']

        subjects_with_grades = 0
        for field in subject_fields:
            if field in data:
                grade = data[field]
                if grade and str(grade).strip():
                    grades[field] = str(grade).strip().upper()
                    subjects_with_grades += 1
        
        supplied_agp = data.get('official_agp')
        official_agp = None
        if supplied_agp not in (None, ''):
            if isinstance(supplied_agp, bool) or not str(supplied_agp).isdigit() or not 0 <= int(supplied_agp) <= 84:
                return jsonify({'success': False, 'error': 'AGP must be a whole number from 0 to 84.'}), 400
            official_agp = int(supplied_agp)
        results, cluster_details = calculate_all_clusters(grades, aggregate_override=official_agp)
        grade_aggregate, top_7_subjects = get_aggregate_points(grades)
        aggregate_points = official_agp if official_agp is not None else grade_aggregate
        
        result_id = str(uuid.uuid4())
        result_data = {
            'result_id': result_id,
            'user_id': session['user_id'],
            'kcse_index': session.get('kcse_index'),
            'email': session.get('email'),
            'grades': grades,
            'results': results,
            'cluster_details': cluster_details,
            'calculation_version': CALCULATION_VERSION,
            'official_agp': official_agp,
            'grade_aggregate_points': grade_aggregate,
            'aggregate_points': aggregate_points,
            'top_7_subjects': [{'subject': s, 'points': p} for s, p in top_7_subjects],
            'calculated_at': datetime.now()
        }

        recovery_remaining = user.get('payment_issue_recovery_remaining')
        if recovery_remaining is not None:
            try:
                recovery_remaining = int(recovery_remaining)
            except (TypeError, ValueError):
                recovery_remaining = 0
            if recovery_remaining < 1:
                return jsonify({'success': False, 'error': 'Your one-time payment recovery calculation has already been used.'}), 403
            claim = users_collection.update_one(
                {'user_id': session['user_id'], 'payment_issue_recovery_remaining': {'$gt': 0}},
                {'$inc': {'payment_issue_recovery_remaining': -1},
                 '$set': {'payment_issue_recovery_consumed_at': datetime.now()}}
            )
            if not claim or claim.modified_count != 1:
                return jsonify({'success': False, 'error': 'Your one-time payment recovery calculation has already been used.'}), 403
        
        results_collection.insert_one(result_data)
        email_sent = False
        try:
            recipient = user.get('email') or session.get('email')
            if recipient:
                email_sent = send_calculation_email(recipient, result_data)
        except Exception:
            logger.exception('Could not email the calculated cluster results')
        
        return jsonify({
            'success': True,
            'results': results,
            'details': cluster_details,
            'aggregate_points': aggregate_points,
            'top_7_subjects': result_data['top_7_subjects'],
            'result_id': result_id,
            'subjects_count': subjects_with_grades,
            'official_agp': official_agp,
            'grade_aggregate_points': grade_aggregate,
            'estimate_adjustment': ESTIMATE_ADJUSTMENT,
            'formula': 'Estimated points = max(0, √((x/48) × (y/84)) × 48 − 3)',
            'note': 'x = sum of 4 unique cluster subjects, y = aggregate points (best 7 subjects)',
            'deviation_note': 'The minus-three adjustment is a provisional estimate. Official KUCCPS weights may differ.',
            'email_sent': email_sent,
            'warning': 'At least 7 subjects needed for accurate calculation' if subjects_with_grades < 7 else None
        })
        
    except Exception as e:
        logger.error(f"Calculate error: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/my_results')
def my_results():
    try:
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Not logged in'}), 401
        
        user = users_collection.find_one({'user_id': session['user_id']})
        
        if not user:
            session.clear()
            return jsonify({'success': False, 'error': 'User not found'}), 404
        
        user_results = list(results_collection.find(
            {'user_id': session['user_id']},
            sort=[('calculated_at', -1)]
        ).limit(10))
        
        results_list = []
        for result in user_results:
            results_list.append({
                'result_id': result.get('result_id'),
                'calculated_at': result.get('calculated_at').isoformat() if result.get('calculated_at') else None,
                'aggregate_points': result.get('aggregate_points', 0)
            })
        
        return jsonify({
            'success': True,
            'kcse_index': user.get('kcse_index'),
            'email': user.get('email'),
            'payment_status': user.get('payment_status'),
            'can_calculate': user.get('payment_status') == 'completed',
            'results': results_list
        })
        
    except Exception as e:
        logger.error(f"My results error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/retrieve_results', methods=['POST'])
def retrieve_results():
    try:
        data = request.json
        kcse_index = data.get('kcse_index', '').strip()
        mpesa_receipt = data.get('mpesa_receipt', '').strip().upper()
        
        payment = payments_collection.find_one({
            'mpesa_receipt': mpesa_receipt,
            'kcse_index': kcse_index,
            'status': 'completed'
        })
        
        if not payment:
            return jsonify({
                'success': False,
                'error': 'No results found. Check your KCSE index and M-Pesa receipt.'
            }), 404
        
        latest_result = results_collection.find_one(
            {'user_id': payment['user_id']},
            sort=[('calculated_at', -1)]
        )
        
        if not latest_result:
            return jsonify({
                'success': False,
                'error': 'No calculation found. Please calculate first.'
            }), 404
        
        session['user_id'] = payment['user_id']
        session['kcse_index'] = kcse_index
        grades = dict(latest_result.get('grades', {}))
        if 'mathematics_a' not in grades and 'mathematics' in grades:
            grades['mathematics_a'] = grades.pop('mathematics')
        official_agp = latest_result.get('official_agp')
        recalculated = latest_result.get('calculation_version') != CALCULATION_VERSION
        if recalculated:
            results, details = calculate_all_clusters(grades, aggregate_override=official_agp)
            grade_aggregate, top = get_aggregate_points(grades)
            aggregate = official_agp if official_agp is not None else grade_aggregate
            top_subjects = [{'subject': s, 'points': p} for s, p in top]
        else:
            results = latest_result.get('results', {})
            details = latest_result.get('cluster_details')
            aggregate = latest_result.get('aggregate_points', 0)
            grade_aggregate = latest_result.get('grade_aggregate_points', aggregate)
            top_subjects = latest_result.get('top_7_subjects', [])
        
        return jsonify({
            'success': True,
            'grades': grades,
            'results': results,
            'details': details,
            'recalculated': recalculated,
            'calculation_version': CALCULATION_VERSION,
            'official_agp': official_agp,
            'grade_aggregate_points': grade_aggregate,
            'estimate_adjustment': ESTIMATE_ADJUSTMENT,
            'aggregate_points': aggregate,
            'top_7_subjects': top_subjects
        })
        
    except Exception as e:
        logger.error(f"Retrieve results error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/logout')
def logout():
    session.clear()
    return jsonify({'success': True, 'message': 'Logged out successfully'})

# ===== ADMIN ROUTES =====

ADMIN_CREDENTIALS = {
    'username': os.getenv('ADMIN_USERNAME', 'admin'),
    'password': os.getenv('ADMIN_PASSWORD', 'admin123')
}

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'admin_logged_in' not in session:
            return redirect('/admin/login')
        return f(*args, **kwargs)
    return decorated_function

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        if username == ADMIN_CREDENTIALS['username'] and password == ADMIN_CREDENTIALS['password']:
            session['admin_logged_in'] = True
            return redirect('/admin/dashboard')
        else:
            return render_template('admin_login.html', error='Invalid credentials')
    
    return render_template('admin_login.html')

@app.route('/admin/logout')
def admin_logout():
    session.pop('admin_logged_in', None)
    return redirect('/admin/login')

@app.route('/admin/dashboard')
@admin_required
def admin_dashboard():
    return render_template('admin_dashboard.html')

@app.route('/admin/api/stats')
@admin_required
def admin_stats():
    try:
        # Get ALL completed payments
        all_completed = list(payments_collection.find({'status': 'completed'}))
        
        # Calculate total from ALL completed payments (real-time total)
        total_amount = sum(p.get('amount', PAYMENT_AMOUNT) for p in all_completed)
        total_successful = len(all_completed)
        
        # Get failed payments count
        failed_payments = payments_collection.count_documents({'status': 'failed'})
        
        # Get user stats
        total_users = users_collection.count_documents({})
        paid_users = users_collection.count_documents({'payment_status': 'completed'})
        
        # Get pending payment issues count
        pending_issues = 0
        auto_resolved_issues = 0
        try:
            if db is not None and hasattr(payment_issues_collection, 'count_documents'):
                pending_issues = payment_issues_collection.count_documents({'status': {'$in': ['pending', 'checking', 'processing']}})
                auto_resolved_issues = payment_issues_collection.count_documents({'status': 'auto_resolved'})
        except:
            pass
        
        # Get recent payments (last 50) for display
        recent_payments = list(payments_collection.find(
            {'status': 'completed'},
            sort=[('created_at', -1)],
            limit=50
        ))
        
        # Format recent payments
        formatted_payments = []
        for payment in recent_payments:
            user = users_collection.find_one({'user_id': payment.get('user_id')})
            
            formatted_payments.append({
                'created_at': payment.get('created_at').isoformat() if payment.get('created_at') else datetime.now().isoformat(),
                'mpesa_receipt': payment.get('mpesa_receipt', 'N/A'),
                'kcse_index': payment.get('kcse_index', user.get('kcse_index', 'N/A') if user else 'N/A'),
                'amount': payment.get('amount', PAYMENT_AMOUNT),
                'status': payment.get('status', 'completed'),
                'manual_payment': payment.get('manual_payment', False)
            })
        
        # Calculate conversion rate
        conversion_rate = round((paid_users / total_users * 100), 2) if total_users > 0 else 0
        
        return jsonify({
            'success': True,
            'stats': {
                'total_amount': total_amount,
                'total_successful': total_successful,
                'failed_payments': failed_payments,
                'total_users': total_users,
                'paid_users': paid_users,
                'pending_users': total_users - paid_users,
                'pending_issues': pending_issues,
                'auto_resolved_issues': auto_resolved_issues,
                'conversion_rate': conversion_rate
            },
            'recent_payments': formatted_payments
        })
        
    except Exception as e:
        logger.error(f"Admin stats error: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/users')
@admin_required
def admin_users():
    try:
        users = list(users_collection.find({}, sort=[('created_at', -1)]))
        for user in users:
            user['_id'] = str(user['_id'])
            if user.get('created_at'):
                user['created_at'] = user['created_at'].isoformat()
        
        return jsonify({'success': True, 'users': users})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/manual-payment', methods=['POST'])
@admin_required
def admin_manual_payment():
    try:
        data = request.json
        kcse_index = data.get('kcse_index', '').strip()
        email = data.get('email', '').strip().lower()
        mpesa_receipt = data.get('mpesa_receipt', '').strip().upper()
        phone_number = data.get('phone_number', '').strip()
        
        user = users_collection.find_one({
            '$or': [{'kcse_index': kcse_index}, {'email': email}]
        })
        
        if user:
            user_id = user['user_id']
            users_collection.update_one(
                {'user_id': user_id},
                {'$set': {
                    'payment_status': 'completed',
                    'payment_receipt': mpesa_receipt,
                    'manual_activation': True,
                    'activated_at': datetime.now(),
                    'phone_number': phone_number or user.get('phone_number')
                }}
            )
        else:
            user_id = str(uuid.uuid4())
            users_collection.insert_one({
                'user_id': user_id,
                'kcse_index': kcse_index,
                'email': email,
                'phone_number': phone_number,
                'created_at': datetime.now(),
                'payment_status': 'completed',
                'payment_receipt': mpesa_receipt,
                'manual_activation': True,
                'activated_at': datetime.now()
            })
        
        payments_collection.insert_one({
            'transaction_id': str(uuid.uuid4()),
            'user_id': user_id,
            'kcse_index': kcse_index,
            'mpesa_receipt': mpesa_receipt,
            'amount': data.get('amount', PAYMENT_AMOUNT),
            'status': 'completed',
            'manual_payment': True,
            'created_at': datetime.now()
        })
        
        return jsonify({'success': True, 'message': 'Manual payment added', 'user_id': user_id})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/user/<user_id>', methods=['DELETE'])
@admin_required
def admin_delete_user(user_id):
    try:
        users_collection.delete_one({'user_id': user_id})
        payments_collection.delete_many({'user_id': user_id})
        results_collection.delete_many({'user_id': user_id})
        pdfs_collection.delete_many({'user_id': user_id})
        return jsonify({'success': True, 'message': f'User {user_id} deleted'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/failed-payments')
@admin_required
def admin_failed_payments():
    try:
        failed = list(payments_collection.find({'status': 'failed'}))
        for payment in failed:
            payment['_id'] = str(payment['_id'])
        return jsonify({'success': True, 'payments': failed})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/check-manual-payment', methods=['POST'])
def check_manual_payment():
    try:
        data = request.json
        identifier = data.get('identifier', '').strip().lower()
        
        if not identifier:
            return jsonify({'success': True, 'has_manual_payment': False})
        
        query = {}
        if '@' in identifier:
            query['email'] = identifier
        else:
            query['kcse_index'] = identifier
        
        query.update({
            'manual_activation': True,
            'manual_expired': {'$ne': True},
            'manual_used': {'$ne': True}
        })
        
        user = users_collection.find_one(query)
        
        if user:
            activated_at = user.get('activated_at')
            if activated_at and (datetime.now() - activated_at).days <= 30:
                return jsonify({
                    'success': True,
                    'has_manual_payment': True,
                    'user_id': user['user_id']
                })
        
        return jsonify({'success': True, 'has_manual_payment': False})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
import os
from werkzeug.utils import secure_filename
import base64

# Configuration for uploads
UPLOAD_FOLDER = 'uploads/payment_issues'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

# Create upload folder if it doesn't exist
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # 5MB

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# Create payment_issues collection if using MongoDB
# Create payment_issues collection if using MongoDB
# Create payment_issues collection if using MongoDB (only once)
if db is not None:
    payment_issues_collection = db['payment_issues']
    # Create index for faster queries
    payment_issues_collection.create_index('kcse_index')
    payment_issues_collection.create_index('email')
    payment_issues_collection.create_index('status')
    print("✅ Payment issues collection ready")
else:
    payment_issues_collection = DummyCollection()
    print("⚠️ Using dummy collection for payment issues")

# ===== PAYMENT ISSUE REPORTING ROUTES =====

def find_verified_payment_for_issue(kcse_index, mpesa_receipt):
    """Return one completed, real payment matching both receipt and student index."""
    matches = list(payments_collection.find({
        'mpesa_receipt': mpesa_receipt,
        'status': 'completed'
    }))
    if len(matches) != 1:
        return None
    payment = matches[0]
    if payment.get('simulated') or payment.get('manual_payment'):
        return None
    if payment.get('kcse_index') != kcse_index:
        return None
    try:
        amount = float(payment.get('amount', 0))
    except (TypeError, ValueError):
        return None
    if amount < PAYMENT_AMOUNT or not payment.get('user_id'):
        return None
    return payment

def activate_verified_user(payment, kcse_index, email, receipt):
    now = datetime.now()
    user = users_collection.find_one({'user_id': payment['user_id']})
    if user and user.get('kcse_index') and user['kcse_index'] != kcse_index:
        return None
    if not user:
        conflicting_user = users_collection.find_one({'kcse_index': kcse_index})
        if conflicting_user and conflicting_user.get('user_id') != payment['user_id']:
            return None
        users_collection.insert_one({
            'user_id': payment['user_id'], 'kcse_index': kcse_index,
            'email': email, 'created_at': now, 'payment_status': 'completed',
            'payment_receipt': receipt, 'manual_activation': False,
            'payment_verified_by': 'matched_completed_mpesa_transaction',
            'payment_verified_at': now,
            'payment_issue_recovery_remaining': 1
        })
        user = users_collection.find_one({'user_id': payment['user_id']}) or {
            'user_id': payment['user_id'], 'kcse_index': kcse_index, 'email': email
        }
    else:
        users_collection.update_one(
            {'user_id': payment['user_id']},
            {'$set': {
                'payment_status': 'completed', 'payment_receipt': receipt,
                'payment_verified_by': 'matched_completed_mpesa_transaction',
                'payment_verified_at': now, 'updated_at': now,
                'payment_issue_recovery_remaining': 1
            }}
        )
    return user

@app.route('/api/report-payment-issue', methods=['POST'])
def report_payment_issue():
    """Handle user payment issue reports"""
    try:
        kcse_index = normalize_payment_account(request.form.get('kcse_index', ''))
        email = request.form.get('email', '').strip().lower()
        mpesa_receipt = request.form.get('mpesa_receipt', '').strip().upper()
        
        # Validate inputs
        if not kcse_index or not email or not mpesa_receipt:
            return jsonify({'success': False, 'error': 'All fields are required'}), 400
        
        is_valid_index, index_msg = validate_payment_account(kcse_index)
        if not is_valid_index:
            return jsonify({'success': False, 'error': index_msg}), 400
        
        if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
            return jsonify({'success': False, 'error': 'Invalid email address'}), 400
        if not re.fullmatch(r'[A-Z0-9]{8,12}', mpesa_receipt):
            return jsonify({'success': False, 'error': 'Enter the 8–12 character M-Pesa receipt code.'}), 400
        
        verified_payment = find_verified_payment_for_issue(kcse_index, mpesa_receipt)

        # A verified completed M-Pesa transaction needs no screenshot.
        screenshot_file = request.files.get('screenshot')
        has_screenshot = bool(screenshot_file and screenshot_file.filename)
        if verified_payment is None and not has_screenshot and not mpesa_status_is_configured():
            return jsonify({'success': False, 'error': 'Automatic M-Pesa checking is unavailable. Attach a payment screenshot for staff review.'}), 400
        if screenshot_file and screenshot_file.filename and not allowed_file(screenshot_file.filename):
            return jsonify({'success': False, 'error': 'Only image files (PNG, JPG, JPEG) are allowed'}), 400
        
        # Check if user already has a pending request
        existing_request = payment_issues_collection.find_one({
            '$or': [
                {'kcse_index': kcse_index},
                {'email': email},
                {'mpesa_receipt': mpesa_receipt}
            ],
            'status': {'$in': ['pending', 'checking', 'approved', 'auto_resolved']}
        })
        
        if existing_request:
            if existing_request['status'] in ('pending', 'checking'):
                return jsonify({
                    'success': True,
                    'status': existing_request.get('status'),
                    'message': 'Your payment report is already being processed.',
                    'issue_id': existing_request.get('issue_id'),
                    'email_sent': False
                })
            elif existing_request['status'] in ('approved', 'auto_resolved'):
                return jsonify({
                    'success': False,
                    'error': 'Your payment is already verified. Return to the calculator to continue.'
                }), 400
        
        filename = None
        filepath = None
        screenshot_data = None
        screenshot_mime = None
        if verified_payment is None and has_screenshot:
            safe_name = secure_filename(screenshot_file.filename)
            filename = secure_filename(f"{kcse_index}_{int(time.time())}_{safe_name}")
            screenshot_bytes = screenshot_file.read()
            if not screenshot_bytes:
                return jsonify({'success': False, 'error': 'The uploaded screenshot is empty.'}), 400
            screenshot_data = Binary(screenshot_bytes)
            screenshot_mime = mimetypes.guess_type(safe_name)[0] or 'application/octet-stream'
        
        # Create payment issue record
        issue_id = str(uuid.uuid4())
        issue_data = {
            'issue_id': issue_id,
            'kcse_index': kcse_index,
            'payment_account': kcse_index,
            'email': email,
            'mpesa_receipt': mpesa_receipt,
            'screenshot_path': filepath,
            'screenshot_filename': filename,
            'screenshot_data': screenshot_data,
            'screenshot_mime': screenshot_mime,
            'status': 'auto_resolved' if verified_payment else ('checking' if mpesa_status_is_configured() else 'pending'),
            'reported_at': datetime.now(),
            'resolved_at': datetime.now() if verified_payment else None,
            'resolved_user_id': verified_payment.get('user_id') if verified_payment else None,
            'resolution_source': 'verified_completed_mpesa_transaction' if verified_payment else None,
            'matched_payment_id': str(verified_payment.get('_id')) if verified_payment else None,
            'approved_at': None,
            'admin_notes': None
        }
        
        payment_issues_collection.insert_one(issue_data)
        if verified_payment:
            user = activate_verified_user(verified_payment, kcse_index, email, mpesa_receipt)
            if not user:
                payment_issues_collection.update_one({'issue_id': issue_id}, {'$set': {
                    'status': 'pending', 'resolution_source': None, 'matched_payment_id': None
                }})
                return jsonify({'success': True, 'status': 'pending',
                                'message': 'Your payment was found, but the account details need a quick review.',
                                'issue_id': issue_id, 'can_calculate': False})
            session['user_id'] = verified_payment['user_id']
            session['kcse_index'] = kcse_index
            session['email'] = user.get('email') or email
            email_sent = send_approval_email(email, kcse_index, mpesa_receipt, issue_id)
            return jsonify({
                'success': True, 'status': 'auto_resolved',
                'message': 'Completed payment verified. You have one calculation available to resubmit your grades.',
                'issue_id': issue_id, 'can_calculate': True,
                'user_id': verified_payment['user_id'], 'email_sent': email_sent
            })
        
        status = 'pending'
        if mpesa_status_is_configured():
            try:
                status_query = request_mpesa_transaction_status(mpesa_receipt, issue_id)
                if status_query.get('accepted'):
                    status = 'checking'
                    payment_issues_collection.update_one({'issue_id': issue_id}, {'$set': {
                        'status_check_conversation_id': status_query.get('conversation_id'),
                        'status_check_originator_conversation_id': status_query.get('originator_conversation_id'),
                        'status_check_submitted_at': datetime.now()
                    }})
                else:
                    payment_issues_collection.update_one({'issue_id': issue_id}, {'$set': {
                        'status': 'pending', 'status_check_error': status_query.get('error')
                    }})
            except Exception as status_error:
                logger.exception('Could not submit M-Pesa transaction status query')
                payment_issues_collection.update_one({'issue_id': issue_id}, {'$set': {
                    'status': 'pending', 'status_check_error': str(status_error)[:300]
                }})
        email_sent = send_confirmation_email(email, kcse_index, issue_id)
        return jsonify({
            'success': True,
            'status': status,
            'message': ('Safaricom is checking the M-Pesa receipt. You can check this report for the result.'
                        if status == 'checking' else 'Your report is saved for staff review. You can check this report for updates.'),
            'issue_id': issue_id,
            'email_sent': email_sent
        })
        
    except Exception as e:
        logger.error(f"Payment issue report error: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/payment-issues')
@admin_required
def admin_get_payment_issues():
    """Get pending reports or recent report history without exposing server paths."""
    try:
        requested_status = request.args.get('status', 'pending')
        issue_filter = {'status': requested_status} if requested_status != 'all' else {
            'status': {'$in': ['pending', 'checking', 'processing', 'auto_resolved', 'approved', 'rejected']}
        }
        issues = list(payment_issues_collection.find(
            issue_filter,
            sort=[('reported_at', -1)]
        ).limit(200))
        
        for issue in issues:
            for key in ('_id', 'issue_id', 'matched_payment_id'):
                if issue.get(key) is not None:
                    issue[key] = str(issue[key])
            for key in ('reported_at', 'resolved_at', 'approved_at', 'rejected_at'):
                if issue.get(key):
                    issue[key] = issue[key].isoformat()
            issue['has_screenshot'] = bool(issue.get('screenshot_data') or issue.get('screenshot_path'))
            issue.pop('screenshot_path', None)
            issue.pop('screenshot_data', None)
            issue.pop('screenshot_mime', None)
        
        return jsonify({'success': True, 'issues': issues})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/payment-issues/<issue_id>', methods=['POST'])
@admin_required
def admin_approve_payment_issue(issue_id):
    """Approve a payment issue and create manual payment"""
    try:
        data = request.json or {}
        action = data.get('action')  # 'approve' or 'reject'
        admin_notes = data.get('admin_notes', '')
        
        issue = payment_issues_collection.find_one({'issue_id': issue_id})
        
        if not issue:
            return jsonify({'success': False, 'error': 'Issue not found'}), 404
        if issue.get('status') != 'pending':
            return jsonify({'success': False, 'error': f"This report is already {issue.get('status', 'processed')}."}), 409
        
        if action == 'approve':
            # Create manual payment for the user
            kcse_index = issue['kcse_index']
            email = issue['email']
            mpesa_receipt = issue['mpesa_receipt']

            verified_payment = find_verified_payment_for_issue(kcse_index, mpesa_receipt)
            if verified_payment:
                verified_user = activate_verified_user(verified_payment, kcse_index, email, mpesa_receipt)
                if not verified_user:
                    return jsonify({'success': False, 'error': 'The receipt matches a different account. Resolve the account mismatch before activation.'}), 409
                payment_issues_collection.update_one(
                    {'issue_id': issue_id, 'status': 'pending'},
                    {'$set': {
                        'status': 'auto_resolved', 'resolved_at': datetime.now(),
                        'resolution_source': 'verified_completed_mpesa_transaction',
                        'matched_payment_id': str(verified_payment.get('_id')),
                        'admin_notes': admin_notes
                    }}
                )
                send_approval_email(email, kcse_index, mpesa_receipt, issue_id)
                return jsonify({
                    'success': True, 'status': 'auto_resolved',
                    'message': f'Existing M-Pesa payment verified for {kcse_index}. No duplicate payment record was created.',
                    'user_id': verified_payment['user_id']
                })
            
            # Check if user exists
            user = users_collection.find_one({
                '$or': [{'kcse_index': kcse_index}, {'email': email}]
            })
            
            if user:
                user_id = user['user_id']
                users_collection.update_one(
                    {'user_id': user_id},
                    {'$set': {
                        'payment_status': 'completed',
                        'payment_receipt': mpesa_receipt,
                        'manual_activation': True,
                        'activated_at': datetime.now(),
                        'payment_verified_by': 'admin',
                        'payment_verified_at': datetime.now(),
                        'payment_issue_recovery_remaining': 1
                    }}
                )
            else:
                # Create new user
                user_id = str(uuid.uuid4())
                users_collection.insert_one({
                    'user_id': user_id,
                    'kcse_index': kcse_index,
                    'email': email,
                    'created_at': datetime.now(),
                    'payment_status': 'completed',
                    'payment_receipt': mpesa_receipt,
                    'manual_activation': True,
                    'activated_at': datetime.now(),
                    'payment_verified_by': 'admin',
                    'payment_verified_at': datetime.now(),
                    'payment_issue_recovery_remaining': 1
                })
            
            # Add payment record
            payments_collection.insert_one({
                'transaction_id': str(uuid.uuid4()),
                'user_id': user_id,
                'kcse_index': kcse_index,
                'mpesa_receipt': mpesa_receipt,
                'amount': PAYMENT_AMOUNT,
                'status': 'completed',
                'manual_payment': True,
                'payment_issue_id': issue_id,
                'created_at': datetime.now(),
                'verified_by': 'admin'
            })
            
            # Update issue status
            payment_issues_collection.update_one(
                {'issue_id': issue_id},
                {'$set': {
                    'status': 'approved',
                    'approved_at': datetime.now(),
                    'resolved_user_id': user_id,
                    'admin_notes': admin_notes,
                    'approved_by': session.get('admin_user', 'admin')
                }}
            )
            
            # Send approval email
            try:
                send_approval_email(email, kcse_index, mpesa_receipt, issue_id)
            except Exception as e:
                logger.error(f"Failed to send approval email: {e}")
            
            # Delete screenshot to save space
            screenshot_path = issue.get('screenshot_path')
            if screenshot_path and os.path.exists(screenshot_path):
                os.remove(screenshot_path)
            
            return jsonify({
                'success': True,
                'message': f'Payment approved for {kcse_index}',
                'user_id': user_id
            })
            
        elif action == 'reject':
            if not admin_notes.strip():
                return jsonify({'success': False, 'error': 'A short reason is required.'}), 400
            # Reject the request
            payment_issues_collection.update_one(
                {'issue_id': issue_id},
                {'$set': {
                    'status': 'rejected',
                    'admin_notes': admin_notes,
                    'rejected_at': datetime.now(),
                    'rejected_by': session.get('admin_user', 'admin')
                }}
            )
            
            # Send rejection email
            try:
                send_rejection_email(issue['email'], issue['kcse_index'], admin_notes)
            except Exception as e:
                logger.error(f"Failed to send rejection email: {e}")
            
            # Delete screenshot to save space
            screenshot_path = issue.get('screenshot_path')
            if screenshot_path and os.path.exists(screenshot_path):
                os.remove(screenshot_path)
            
            return jsonify({
                'success': True,
                'message': f'Request rejected for {issue["kcse_index"]}'
            })
        
        else:
            return jsonify({'success': False, 'error': 'Invalid action'}), 400
            
    except Exception as e:
        logger.error(f"Admin approve payment issue error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/api/payment-issues/<issue_id>/screenshot')
@admin_required
def admin_get_screenshot(issue_id):
    """Serve screenshot for admin review"""
    try:
        issue = payment_issues_collection.find_one({'issue_id': issue_id})
        
        if not issue:
            return jsonify({'error': 'Screenshot not found'}), 404
        if issue.get('screenshot_data'):
            return send_file(
                io.BytesIO(bytes(issue['screenshot_data'])),
                mimetype=issue.get('screenshot_mime') or 'application/octet-stream',
                download_name=issue.get('screenshot_filename') or 'payment-proof'
            )
        if not issue.get('screenshot_path'):
            return jsonify({'error': 'Screenshot not found'}), 404
        
        screenshot_path = issue['screenshot_path']
        
        if not os.path.exists(screenshot_path):
            return jsonify({'error': 'File not found'}), 404
        
        return send_file(screenshot_path, mimetype='image/jpeg')
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/check-pending-activation', methods=['POST'])
def check_pending_activation():
    """Check if user has a pending activation request"""
    try:
        data = request.json
        identifier = data.get('identifier', '')
        
        if not identifier:
            return jsonify({'success': True, 'has_pending_activation': False})
        
        pending = payment_issues_collection.find_one({
            '$or': [
                {'kcse_index': identifier},
                {'email': identifier}
            ],
            'status': 'pending'
        })
        
        if pending:
            return jsonify({
                'success': True,
                'has_pending_activation': True,
                'reported_at': pending['reported_at'].isoformat() if pending.get('reported_at') else None
            })
        
        return jsonify({'success': True, 'has_pending_activation': False})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/payment-issue-status/<issue_id>')
def public_payment_issue_status(issue_id):
    """A UUID confirmation lets the student check status without exposing account data."""
    issue = payment_issues_collection.find_one({'issue_id': issue_id})
    if not issue:
        return jsonify({'success': False, 'error': 'Report not found'}), 404
    can_calculate = False
    if issue.get('status') in ('auto_resolved', 'approved'):
        resolved_user = None
        if issue.get('resolved_user_id'):
            resolved_user = users_collection.find_one({'user_id': issue['resolved_user_id']})
        if not resolved_user:
            resolved_user = users_collection.find_one({'kcse_index': issue.get('kcse_index'), 'payment_status': 'completed'})
        if resolved_user:
            session['user_id'] = resolved_user['user_id']
            session['kcse_index'] = resolved_user.get('kcse_index')
            session['email'] = resolved_user.get('email') or issue.get('email')
            can_calculate = int(resolved_user.get('payment_issue_recovery_remaining', 0) or 0) > 0
    statuses = {
        'checking': 'Safaricom is checking the M-Pesa receipt. This usually takes a short time.',
        'pending': 'Your report is waiting for staff review.',
        'auto_resolved': 'Your payment was verified. One calculation is available to resubmit your grades.',
        'approved': 'Your report was approved. One calculation is available to resubmit your grades.',
        'rejected': issue.get('admin_notes') or 'Your report was reviewed. Contact support if you still need help.'
    }
    return jsonify({
        'success': True,
        'status': issue.get('status'),
        'message': ('Your one-time recovery calculation has already been used.'
                    if issue.get('status') in ('auto_resolved', 'approved') and not can_calculate
                    else statuses.get(issue.get('status'), 'Your report is being processed.')),
        'can_calculate': can_calculate
    })

def find_status_issue(result):
    conversation_id = result.get('ConversationID')
    originator_id = result.get('OriginatorConversationID')
    query = {'status': 'checking', '$or': []}
    if conversation_id:
        query['$or'].append({'status_check_conversation_id': conversation_id})
    if originator_id:
        query['$or'].append({'status_check_originator_conversation_id': originator_id})
    if not query['$or']:
        return None
    return payment_issues_collection.find_one(query)

@app.route('/mpesa/transaction-status/result', methods=['POST'])
def mpesa_transaction_status_result():
    """Process only transaction results signed by this app's callback token."""
    issue = None
    try:
        callback_issue_id = request.args.get('callback_issue_id', '')
        submitted_token = request.args.get('callback_token', '')
        expected_token = mpesa_status_callback_token(callback_issue_id)
        if not hmac.compare_digest(submitted_token, expected_token):
            return jsonify({'ResultCode': 1, 'ResultDesc': 'Invalid callback authorization'}), 403
        payload = request.get_json(silent=True) or {}
        result = payload.get('Result') or payload.get('result') or {}
        issue = find_status_issue(result)
        if not issue or issue.get('issue_id') != callback_issue_id:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'No pending matching query'}), 200
        claim = payment_issues_collection.update_one(
            {'issue_id': issue['issue_id'], 'status': 'checking'},
            {'$set': {'status': 'processing', 'status_callback_received_at': datetime.now()}}
        )
        if not claim or claim.modified_count != 1:
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Query already processed'}), 200

        parameters = result.get('ResultParameters') or {}
        items = parameters.get('ResultParameter', []) if isinstance(parameters, dict) else []
        values = {re.sub(r'[^a-z0-9]', '', str(item.get('Key', '')).lower()): item.get('Value')
                  for item in items if isinstance(item, dict)}
        receipt = str(values.get('receiptno') or values.get('transactionid') or result.get('TransactionID') or '').strip().upper()
        account_ref = (values.get('billrefnumber') or values.get('billreferencenumber') or values.get('accountreference') or
                       values.get('accountnumber') or values.get('reference') or
                       result.get('BillRefNumber') or result.get('AccountReference') or
                       result.get('AccountNumber') or result.get('Reference'))
        account_ref = normalize_payment_account(account_ref) if account_ref else None
        try:
            amount = float(values.get('transactionamount', values.get('amount', 0)) or 0)
        except (TypeError, ValueError):
            amount = 0
        transaction_state = str(values.get('transactionstatus') or '').strip().lower()
        result_code = str(result.get('ResultCode', ''))

        reasons = []
        if result_code != '0' or transaction_state not in ('completed', 'complete', 'success', 'successful'):
            reasons.append('Safaricom did not confirm a completed transaction')
        if receipt != issue.get('mpesa_receipt'):
            reasons.append('receipt number did not match')
        if amount < PAYMENT_AMOUNT:
            reasons.append(f'payment amount was below the required Ksh {PAYMENT_AMOUNT}')
        if not account_ref:
            reasons.append('Safaricom did not return an account reference to match')
        elif account_ref != normalize_payment_account(issue.get('payment_account') or issue.get('kcse_index')):
            reasons.append('Paybill account number did not match')
        if reasons:
            note = 'Automatic check needs staff review: ' + '; '.join(reasons) + '.'
            payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'processing'}, {'$set': {
                'status': 'pending', 'admin_notes': note, 'status_check_result_code': result_code,
                'status_check_result_desc': str(result.get('ResultDesc', ''))[:300],
                'status_check_completed_at': datetime.now()
            }})
            send_issue_email(issue['email'], 'We could not confirm your payment automatically',
                             f'{note} Your report is available for staff review.')
            return jsonify({'ResultCode': 0, 'ResultDesc': 'Report moved to staff review'}), 200

        existing_payment = payments_collection.find_one({'mpesa_receipt': receipt, 'status': 'completed'})
        if existing_payment:
            verified_payment = find_verified_payment_for_issue(issue['kcse_index'], receipt)
            if not verified_payment:
                note = 'Receipt is already linked to a different account; staff review is required.'
                payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'processing'}, {'$set': {
                    'status': 'pending', 'admin_notes': note, 'status_check_completed_at': datetime.now()
                }})
                return jsonify({'ResultCode': 0, 'ResultDesc': 'Report moved to staff review'}), 200
            user = activate_verified_user(verified_payment, issue['kcse_index'], issue['email'], receipt)
            if not user:
                raise RuntimeError('Could not safely activate the verified account.')
            user_id = verified_payment['user_id']
            payment_id = str(verified_payment.get('_id'))
        else:
            user = users_collection.find_one({'kcse_index': issue['kcse_index']})
            conflicting_email = users_collection.find_one({'email': issue['email']})
            if conflicting_email and conflicting_email.get('kcse_index') not in (None, issue['kcse_index']):
                note = 'Email is associated with a different account; staff review is required.'
                payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'processing'}, {'$set': {
                    'status': 'pending', 'admin_notes': note, 'status_check_completed_at': datetime.now()
                }})
                return jsonify({'ResultCode': 0, 'ResultDesc': 'Report moved to staff review'}), 200
            user_id = user.get('user_id') if user else str(uuid.uuid4())
            now = datetime.now()
            if user:
                users_collection.update_one({'user_id': user_id}, {'$set': {
                    'email': issue['email'], 'payment_status': 'completed', 'payment_receipt': receipt,
                    'payment_verified_by': 'safaricom_transaction_status', 'payment_verified_at': now,
                    'payment_issue_recovery_remaining': 1
                }})
            else:
                users_collection.insert_one({
                    'user_id': user_id, 'kcse_index': issue['kcse_index'], 'email': issue['email'],
                    'created_at': now, 'payment_status': 'completed', 'payment_receipt': receipt,
                    'manual_activation': False, 'payment_verified_by': 'safaricom_transaction_status',
                    'payment_verified_at': now, 'payment_issue_recovery_remaining': 1
                })
            inserted = payments_collection.insert_one({
                'transaction_id': str(uuid.uuid4()), 'user_id': user_id,
                'kcse_index': issue['kcse_index'], 'mpesa_receipt': receipt,
                'amount': amount, 'status': 'completed', 'manual_payment': False,
                'verified_by': 'safaricom_transaction_status', 'payment_issue_id': issue['issue_id'],
                'transaction_status_result': True, 'created_at': now
            })
            payment_id = str(inserted.inserted_id)

        payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'processing'}, {'$set': {
            'status': 'auto_resolved', 'resolved_at': datetime.now(), 'resolved_user_id': user_id,
            'matched_payment_id': payment_id, 'resolution_source': 'safaricom_transaction_status',
            'status_check_result_code': result_code,
            'status_check_result_desc': str(result.get('ResultDesc', ''))[:300],
            'status_check_completed_at': datetime.now()
        }})
        send_approval_email(issue['email'], issue['kcse_index'], receipt, issue['issue_id'])
        return jsonify({'ResultCode': 0, 'ResultDesc': 'Payment verified and one recovery calculation granted'}), 200
    except Exception:
        logger.exception('M-Pesa Transaction Status callback processing failed')
        if issue:
            try:
                payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'processing'}, {'$set': {
                    'status': 'pending', 'admin_notes': 'Safaricom confirmation needs staff review.',
                    'status_check_completed_at': datetime.now()
                }})
            except Exception:
                logger.exception('Could not move failed callback to staff review')
        return jsonify({'ResultCode': 1, 'ResultDesc': 'Callback processing failed'}), 500

@app.route('/mpesa/transaction-status/timeout', methods=['POST'])
def mpesa_transaction_status_timeout():
    callback_issue_id = request.args.get('callback_issue_id', '')
    submitted_token = request.args.get('callback_token', '')
    if not hmac.compare_digest(submitted_token, mpesa_status_callback_token(callback_issue_id)):
        return jsonify({'ResultCode': 1, 'ResultDesc': 'Invalid callback authorization'}), 403
    result = (request.get_json(silent=True) or {}).get('Result', {})
    issue = find_status_issue(result)
    if issue and issue.get('issue_id') == callback_issue_id:
        payment_issues_collection.update_one({'issue_id': issue['issue_id'], 'status': 'checking'}, {'$set': {
            'status': 'pending', 'admin_notes': 'Safaricom status query timed out; staff review is required.',
            'status_check_completed_at': datetime.now()
        }})
        send_issue_email(issue['email'], 'Payment verification is taking longer',
                         'Safaricom did not return a result in time. Your report has been sent for staff review.')
    return jsonify({'ResultCode': 0, 'ResultDesc': 'Timeout recorded'}), 200

def send_issue_email(recipient, subject, body):
    brevo_key = os.getenv('BREVO_API_KEY')
    brevo_sender_email = os.getenv('BREVO_SENDER_EMAIL')
    brevo_sender_name = os.getenv('BREVO_SENDER_NAME', 'KUCCPS Cluster Points Calculator')
    if brevo_key and brevo_sender_email:
        try:
            response = requests.post(
                'https://api.brevo.com/v3/smtp/email',
                headers={'api-key': brevo_key, 'accept': 'application/json', 'content-type': 'application/json'},
                json={
                    'sender': {'name': brevo_sender_name, 'email': brevo_sender_email},
                    'to': [{'email': recipient}], 'subject': subject,
                    'textContent': body,
                    'htmlContent': '<div style="font-family:Arial,sans-serif;line-height:1.6;color:#17212b">'
                                   f'<h2 style="color:#8f1720">{html_escape(subject)}</h2>'
                                   f'<p>{html_escape(body).replace(chr(10), "<br>")}</p>'
                                   '<p>KUCCPS Cluster Points Calculator</p></div>'
                },
                timeout=15
            )
            response.raise_for_status()
            return True
        except Exception:
            logger.exception('Brevo email delivery failed; checking SMTP fallback')

    host = os.getenv('SMTP_HOST')
    sender = os.getenv('SMTP_FROM') or os.getenv('SMTP_USERNAME')
    username = os.getenv('SMTP_USERNAME')
    password = os.getenv('SMTP_PASSWORD')
    if not host or not sender or not username or not password:
        logger.info('Email not sent because SMTP_HOST, SMTP_FROM, SMTP_USERNAME and SMTP_PASSWORD are not configured.')
        return False
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = sender
    message['To'] = recipient
    message.set_content(body)
    port = int(os.getenv('SMTP_PORT', '587'))
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=15) as server:
                server.login(username, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                if os.getenv('SMTP_USE_TLS', 'true').lower() == 'true':
                    server.starttls(context=ssl.create_default_context())
                server.login(username, password)
                server.send_message(message)
        return True
    except Exception:
        logger.exception('Could not send payment issue email')
        return False

def send_calculation_email(recipient, result_data):
    results = result_data.get('results') or {}
    lines = [
        f"Your cluster point estimate is ready for KCSE index {result_data.get('kcse_index') or 'your account'}.",
        f"Aggregate points (AGP): {result_data.get('aggregate_points', 0)} / 84",
        '', 'Cluster estimates:'
    ]
    for cluster_id in sorted(results, key=lambda value: int(value) if str(value).isdigit() else 999):
        cluster = results[cluster_id]
        if isinstance(cluster, dict):
            points = cluster.get('points', cluster.get('cluster_points', 0))
            name = cluster.get('name') or f'Cluster {cluster_id}'
        else:
            points = cluster
            name = f'Cluster {cluster_id}'
        try:
            lines.append(f'{name}: {float(points):.3f}')
        except (TypeError, ValueError):
            lines.append(f'{name}: {points}')
    lines += ['', 'These are estimates. Check the KUCCPS student portal for your official cluster weights.']
    body = '\n'.join(lines)
    subject = 'Your KCSE cluster point results'
    brevo_key = os.getenv('BREVO_API_KEY')
    sender_email = os.getenv('BREVO_SENDER_EMAIL')
    sender_name = os.getenv('BREVO_SENDER_NAME', 'KUCCPS Cluster Points Calculator')
    if brevo_key and sender_email:
        rows = []
        for cluster_id in sorted(results, key=lambda value: int(value) if str(value).isdigit() else 999):
            cluster = results[cluster_id]
            if isinstance(cluster, dict):
                points = cluster.get('points', cluster.get('cluster_points', 0))
                name = cluster.get('name') or f'Cluster {cluster_id}'
            else:
                points, name = cluster, f'Cluster {cluster_id}'
            try:
                rendered_points = f'{float(points):.3f}'
            except (TypeError, ValueError):
                rendered_points = str(points)
            rows.append(f'<tr><td style="padding:8px;border-bottom:1px solid #e5e7eb">{html_escape(str(name))}</td>'
                        f'<td style="padding:8px;border-bottom:1px solid #e5e7eb;text-align:right"><strong>{html_escape(rendered_points)}</strong></td></tr>')
        html_body = (
            '<div style="font-family:Arial,sans-serif;max-width:640px;margin:auto;color:#17212b;line-height:1.55">'
            '<div style="background:#8f1720;color:white;padding:22px;border-radius:12px 12px 0 0">'
            '<h1 style="margin:0;font-size:22px">Your cluster estimates are ready</h1></div>'
            f'<div style="padding:22px;border:1px solid #e5e7eb;border-radius:0 0 12px 12px">'
            f'<p>KCSE index: <strong>{html_escape(str(result_data.get("kcse_index") or ""))}</strong></p>'
            f'<p>Aggregate points (AGP): <strong>{html_escape(str(result_data.get("aggregate_points", 0)))}/84</strong></p>'
            '<table style="width:100%;border-collapse:collapse"><thead><tr><th style="text-align:left;padding:8px">Cluster</th>'
            '<th style="text-align:right;padding:8px">Estimated points</th></tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
            '<p style="margin-top:18px;color:#52606d">These are estimates. Check the KUCCPS student portal for your official cluster weights.</p>'
            '<p>KUCCPS Cluster Points Calculator</p></div></div>'
        )
        try:
            response = requests.post(
                'https://api.brevo.com/v3/smtp/email',
                headers={'api-key': brevo_key, 'accept': 'application/json', 'content-type': 'application/json'},
                json={'sender': {'name': sender_name, 'email': sender_email},
                      'to': [{'email': recipient}], 'subject': subject,
                      'textContent': body, 'htmlContent': html_body},
                timeout=15
            )
            response.raise_for_status()
            return True
        except Exception:
            logger.exception('Brevo could not deliver cluster results')
    return send_issue_email(recipient, subject, body)

def send_confirmation_email(email, kcse_index, issue_id):
    base_url = PUBLIC_BASE_URL
    status_url = f'{base_url}/?payment_issue_id={issue_id}#gradesForm'
    return send_issue_email(
        email, 'Payment report received',
        f'We received a payment report for KCSE index {kcse_index}. Check its status at {status_url}'
    )

def send_approval_email(email, kcse_index, mpesa_receipt, issue_id=None):
    base_url = PUBLIC_BASE_URL
    next_step = (f' Open the calculator to use your one calculation: {base_url}/?payment_issue_id={issue_id}#gradesForm'
                 if issue_id else f' Open the calculator: {base_url}/#gradesForm')
    return send_issue_email(
        email, 'Payment verified',
        f'Payment receipt {mpesa_receipt} was verified for account {kcse_index}. You have one calculation available to resubmit your grades and receive your cluster point results.{next_step}'
    )

def send_rejection_email(email, kcse_index, reason):
    return send_issue_email(
        email, 'Payment report reviewed',
        f'Your payment report for KCSE index {kcse_index} needs attention. Review note: {reason or "Please contact support."}'
    )
@app.route('/admin/api/delete-failed-payments', methods=['POST'])
@admin_required
def admin_delete_failed_payments():
    """Delete all failed payments"""
    try:
        result = payments_collection.delete_many({'status': 'failed'})
        return jsonify({
            'success': True,
            'message': f'Deleted {result.deleted_count} failed payment records'
        })
    except Exception as e:
        logger.error(f"Delete failed payments error: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

if __name__ == '__main__':
    print("=" * 60)
    print("KCSE Cluster Points Calculator - PRODUCTION READY")
    print("=" * 60)
    print(f"MongoDB: {'✅ Connected' if db is not None else '❌ Not connected'}")
    print(f"M-Pesa Environment: {MPESA_CONFIG['environment']}")
    print(f"Business Shortcode: {MPESA_CONFIG['business_shortcode']}")
    print(f"Callback URL: {MPESA_CONFIG['callback_url']}")
    print(f"Payment Amount: Ksh {PAYMENT_AMOUNT}")
    print("=" * 60)
    
    port = int(os.environ.get('PORT', 8080))
    is_render = os.environ.get('RENDER', False)
    
    if is_render:
        print("Running on Render - Use gunicorn")
    else:
        print(f"\nStarting server on http://0.0.0.0:{port}")
        print("Press CTRL+C to quit")
        print("=" * 60)
        
        try:
            from waitress import serve
            serve(app, host='0.0.0.0', port=port, threads=4)
        except ImportError:
            app.run(debug=True, host='0.0.0.0', port=port, use_reloader=False)
