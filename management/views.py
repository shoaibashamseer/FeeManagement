from django.shortcuts import render, redirect, get_object_or_404
from .models import Student, FeeRecord , Bus , Classroom
from .forms import StudentForm, FeePaymentForm
from django.db.models import F,Q ,Sum, DecimalField
from django.db.models.functions import Coalesce
from datetime import date
import datetime
from django.contrib.auth.decorators import login_required
from django.contrib.auth import logout
from dateutil.relativedelta import relativedelta
from django.contrib import messages
import openpyxl
from django.http import JsonResponse
from collections import defaultdict
from django.contrib.auth.models import User
from django.utils import timezone
from .decorators import allowed_managers
from django.core.exceptions import PermissionDenied
from django.http import Http404
import re

NURSERY_CLASSES = ['LKG A','LKG B','LKG C','LKG D', 'UKG A','UKG B','UKG C','UKG D' '1 A', '2 A', '3 A', '4 A','1 B','2 B','3 B','4 B','1 C','2 C','3 C','4 C']

def get_manager_class_filter(user):
    """
    Returns a dictionary filtering rule based on the logged-in manager's group.
    If superuser, returns empty dict (sees all classes).
    """
    user_groups = user.groups.values_list('name', flat=True)

    if user.is_superuser:
        return None  # No restriction
    elif 'nursery_manager' in user_groups:
        return {'student_class__in': NURSERY_CLASSES}
    elif 'higher_manager' in user_groups:
        return {'exclude_nursery': True}  # Custom flag handled in queries
    else:
        return {'deny_all': True}

@login_required
@allowed_managers(allowed_groups=['nursery_manager'])
def nursery_only_action(request):
    # This view can ONLY be opened by a nursery manager
    pass

@login_required
def login_success(request):

    user_groups = request.user.groups.values_list('name', flat=True)

    # 1. Route to Manager Control Panel if they belong to Admin groups or are a Superuser
    if request.user.is_superuser or 'nursery_manager' in user_groups or 'higher_manager' in user_groups:
        return redirect('manager_dashboard')

    # 2. Otherwise fallback: Route standard employees/teachers to the scanner check-in portal page
    return redirect('scanner_page')

@login_required
def scanner_page(request):
    # Detects if this page was loaded via the "Edit Student" manager button
    action = request.GET.get('action', 'scan')
    return render(request, 'management/scanner.html', {'action': action})

@login_required
def verify_student_ajax(request):
    query_id = request.GET.get('id', '').strip()
    # Capture whether this request came from the "edit" or "scan/fee" page context
    action_context = request.GET.get('action', 'scan').strip()

    # Search both fields simultaneously
    student = Student.objects.filter(
        Q(qr_code=query_id) | Q(admission_no=query_id)
    ).first()

    if student:
        class_filter = get_manager_class_filter(request.user)

        # Security Boundary Enforcement
        if class_filter:
            current_student_class = str(student.student_class).strip()
            is_student_nursery = current_student_class in NURSERY_CLASSES

            if 'student_class__in' in class_filter and not is_student_nursery:
                return JsonResponse({
                    'exists': False,
                    'message': 'Access Denied: This student belongs to the Higher Section.'
                })

            if 'exclude_nursery' in class_filter and is_student_nursery:
                return JsonResponse({
                    'exists': False,
                    'message': 'Access Denied: This student belongs to the Nursery Section.'
                })

        # Dynamic Redirection Logic based on current action context
        if action_context == 'edit':
            target_url = f'/management/student/edit/{student.admission_no}/'
        else:
            # For staff fee collecting or general scanning info display
            target_url = f'/staff/scan/{student.admission_no}/'

        return JsonResponse({
            'exists': True,
            'redirect_url': target_url
        })

    else:
        return JsonResponse({
            'exists': False,
            'message': f"No student record found matching identifier: '{query_id}'"
        })

def logout_view(request):
    logout(request)
    return redirect('login')

@login_required
def scan_student(request, qr_id):
    # Sanitize inputs to clear hardware scanner artifacts (\r\n)
    #clean_qr_id = str(qr_id).replace('\r', '').replace('\n', '').strip()

    #student = Student.objects.filter(qr_code=qr_id).first() or Student.objects.filter(admission_no=qr_id).first()

    prepared_outstanding_records = []
    total_past_delay = 0
    fees = []

    advance_bus_credit = 0
    yearly_tuition_pending_balance = 0

    student = Student.objects.filter(
        Q(qr_code=qr_id) | Q(admission_no=qr_id)
    ).first()

    today = timezone.now().date()
    if today.month in [1, 2, 3]:
        academic_start_year = today.year - 1
    else:
        academic_start_year = today.year

    session_start = datetime.date(academic_start_year, 6, 1)
    session_end = datetime.date(academic_start_year + 1, 3, 31)

    if student:
        fees = student.fees.all().order_by('-month')

        # 1. Total pools paid inside the active academic session window
        total_bus_paid_pool = int(student.fees.filter(month__gte=session_start, month__lte=session_end).aggregate(Sum('amount_paid'))['amount_paid__sum'] or 0)
        total_tuition_paid_pool = int(student.fees.filter(month__gte=session_start, month__lte=session_end).aggregate(Sum('tuition_amount_paid'))['tuition_amount_paid__sum'] or 0)

        # 2. FIXED TUITION BALANCE CALCULATION (Flat Annual Target - Term Payments)
        base_annual_tuition_charge = int(getattr(student, 'tuition_fee', 0) or 0)

        if total_tuition_paid_pool >= base_annual_tuition_charge:
            yearly_tuition_pending_balance = 0
        else:
            yearly_tuition_pending_balance = base_annual_tuition_charge - total_tuition_paid_pool


        # 3. BUS CHRONOLOGICAL SIMULATION ONLY (Runs strictly for monthly transport tracking)
        current_date_pointer = session_start
        end_date_pointer = min(today.replace(day=1), session_end)

        while current_date_pointer <= end_date_pointer:
            base_bus_charge = int(student.monthly_fee or 0)

            # Rolling Bus Calculator
            if total_bus_paid_pool >= base_bus_charge:
                total_bus_paid_pool -= base_bus_charge
                bus_balance = 0
            else:
                bus_balance = base_bus_charge - total_bus_paid_pool
                total_bus_paid_pool = 0

            # Only append to monthly outstanding list if there's a bus fee delay
            if bus_balance > 0:
                total_past_delay += bus_balance
                prepared_outstanding_records.append({
                    'month_name': current_date_pointer.strftime('%B %Y'),
                    'bus_balance': bus_balance,
                    'tuition_balance': 0, # Kept at 0 since tuition isn't a monthly variable
                    'remaining_balance': bus_balance
                })

            if current_date_pointer.month == 12:
                current_date_pointer = datetime.date(current_date_pointer.year + 1, 1, 1)
            else:
                current_date_pointer = datetime.date(current_date_pointer.year, current_date_pointer.month + 1, 1)

        # Remaining bus money left in the pool is counted as advance credit
        advance_bus_credit = total_bus_paid_pool

        # Merge overall calculations for global templates values
        total_past_delay += yearly_tuition_pending_balance


    # --- POST Handler for Cash Collection ---
    if request.method == 'POST':
        if 'collect_cash' in request.POST and student:
            raw_amount = request.POST.get('amount_paid', '').strip()
            fee_type = request.POST.get('fee_type', 'bus').strip()

            custom_payment_date = request.POST.get('payment_date', '').strip()
            target_payment_date = datetime.datetime.strptime(custom_payment_date, "%Y-%m-%d").date() if custom_payment_date else today

            try:
                amount_received = int(raw_amount) if raw_amount else 0
            except ValueError:
                amount_received = 0

            if amount_received > 0:
                current_month_first_day = today.replace(day=1)

                record, created = student.fees.get_or_create(
                    month=current_month_first_day,
                    defaults={
                        'amount_paid': 0,
                        'tuition_amount_paid': 0,
                        'collected_by': request.user,
                        'payment_date': target_payment_date
                    }
                )

                if fee_type == 'tuition':
                    old_tuition = int(getattr(record, 'tuition_amount_paid', 0) or 0)
                    record.tuition_amount_paid = old_tuition + amount_received
                    label_type = "Tuition Fee"
                else:
                    record.amount_paid = int(record.amount_paid or 0) + amount_received
                    label_type = "Bus Fee"

                record.payment_date = today
                record.collected_by = request.user
                record.save()

                messages.success(request, f"₹{amount_received} successfully posted to {label_type} ledger records!")
            else:
                messages.warning(request, "Collection rejected. Please enter a valid payment amount.")

            return redirect('scan_student', qr_id=qr_id)

    return render(request, 'management/student_detail.html', {
        'student': student,
        'fees': fees,
        'qr_id': qr_id,
        'outstanding_records': prepared_outstanding_records,
        'total_past_delay': total_past_delay, # Includes both unpaid bus months + remaining yearly tuition balance
        'yearly_tuition_pending_balance': yearly_tuition_pending_balance, # Pass directly to display in HTML context
        'total_advance_credit': advance_bus_credit,
        'advance_bus_credit': advance_bus_credit,

    })

@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def manager_dashboard(request):
    class_filter = get_manager_class_filter(request.user)

    if class_filter and 'deny_all' in class_filter:
        raise PermissionDenied

    # REMOVED: bus__isnull=False filter so ALL students in a class are visible
    students_query = Student.objects.all().order_by('student_class', 'name')
    teachers_query = User.objects.filter(is_staff=True, is_superuser=False)

    if class_filter:
        if 'student_class__in' in class_filter:
            students_query = students_query.filter(student_class__in=NURSERY_CLASSES)
            teachers_query = teachers_query.filter(assigned_class__name__in=NURSERY_CLASSES)
        elif 'exclude_nursery' in class_filter:
            students_query = students_query.exclude(student_class__in=NURSERY_CLASSES)
            teachers_query = teachers_query.exclude(assigned_class__name__in=NURSERY_CLASSES)

    total_students_count = students_query.count()
    total_teachers_count = teachers_query.count()

    today = timezone.now().date()

    if today.month in [1, 2, 3]:
        academic_start_year = today.year - 1
    else:
        academic_start_year = today.year

    session_start = datetime.date(academic_start_year, 6, 1)
    session_end = datetime.date(academic_start_year + 1, 3, 31)
    current_month_start = today.replace(day=1)

    total_collection = 0
    total_delay = 0

    class_totals = defaultdict(lambda: {'collected': 0, 'delayed': 0})
    bus_totals = defaultdict(lambda: {'collected': 0, 'delayed': 0})

    # MODIFIED: Now maps a class string directly to a list of students
    grouped_data = defaultdict(list)

    for s in students_query:
        s_class = str(s.student_class).strip()
        base_fee = int(getattr(s, 'monthly_fee', 1000) or 0)

        student_session_records = s.fees.filter(
            month__gte=session_start,
            month__lte=session_end
        )

        bus_session_records = student_session_records.filter(amount_paid__gt=0)
        student_paid = int(student_session_records.aggregate(Sum('amount_paid'))['amount_paid__sum'] or 0)

        if today >= session_start and today <= session_end:
            months_elapsed = (today.year - session_start.year) * 12 + today.month - session_start.month + 1
        elif today > session_end:
            months_elapsed = 10
        else:
            months_elapsed = 1

        student_expected = months_elapsed * base_fee
        student_delay = max(0, student_expected - student_paid)
        s.balance = student_delay

        current_month_record = bus_session_records.filter(month=current_month_start).first()
        s.paid_target_month = bool(current_month_record and current_month_record.amount_paid >= base_fee)

        latest_record = bus_session_records.order_by('-payment_date', '-id').first()
        s.latest_collector = latest_record.collected_by.username if (latest_record and latest_record.collected_by) else None

        total_collection += student_paid
        total_delay += student_delay

        class_totals[s_class]['collected'] += student_paid
        class_totals[s_class]['delayed'] += student_delay

        grouped_data[s_class].append(s)

    class_summary = []
    for c_name, data in class_totals.items():
        class_summary.append({
            'class_name': c_name,
            'total_collected': data['collected'],
            'total_delayed': data['delayed'],
        })


    # MODIFIED: Sort data strictly class-wise alphabetically
    final_dashboard_data = sorted(grouped_data.items())

    return render(request, 'management/manager_dashboard.html', {
        'students': students_query,
        'total_students': total_students_count,
        'total_teachers': total_teachers_count,
        'dashboard_data': final_dashboard_data, # Context format: [ (class_name, [student1, student2...]), ... ]
        'billing_month_name': today.strftime('%B %Y'),
        'total_collection': total_collection,
        'total_delay': total_delay,
        'class_summary': sorted(class_summary, key=lambda x: x['class_name']),

    })
@login_required
@allowed_managers(allowed_groups=['nursery_manager' , 'higher_manager'])
def tuition_fee_report(request):

    class_filter = get_manager_class_filter(request.user)
    if class_filter and 'deny_all' in class_filter:
        raise PermissionDenied

    today = timezone.now().date()

    # Align academic session windows (June to March)
    if today.month in [1, 2, 3]:
        academic_start_year = today.year - 1
    else:
        academic_start_year = today.year

    session_start = datetime.date(academic_start_year, 6, 1)
    session_end = datetime.date(academic_start_year + 1, 3, 31)

    #students_query = Student.objects.all().order_by('name')

    students_query = Student.objects.prefetch_related('fees').all().order_by('name')

    if class_filter:
        if 'student_class__in' in class_filter:

            students_query = students_query.filter(student_class__in=NURSERY_CLASSES)
        elif 'exclude_nursery' in class_filter:

            students_query = students_query.exclude(student_class__in=NURSERY_CLASSES)


    # Grouped map data structure: { "Class 1": [student_records], "Class 2": [...] }
    grouped_report_data = defaultdict(list)

    grand_tuition_collected = 0
    grand_tuition_pending = 0

    for s in students_query:
        s_class = str(s.student_class).strip() or "Unassigned Class"
        total_yearly_tuition_target = int(getattr(s, 'tuition_fee', 0) or 0)

        # Pull payments restricted specifically to the academic session
        student_session_records = s.fees.filter(month__gte=session_start, month__lte=session_end)
        total_tuition_paid = int(student_session_records.aggregate(Sum('tuition_amount_paid'))['tuition_amount_paid__sum'] or 0)

        grand_tuition_collected += total_tuition_paid

        if total_tuition_paid >= total_yearly_tuition_target:

            final_balance = 0
            status_label = "PAID"
        else:

            final_balance = total_yearly_tuition_target - total_tuition_paid
            status_label = "PENDING"
            grand_tuition_pending += final_balance

        grouped_report_data[s_class].append({
            'student': s,
            'tuition_fee': total_yearly_tuition_target,
            'total_paid': total_tuition_paid,
            'balance': final_balance,
            'status': status_label,
            'boarding_point': s.boarding_point if s.boarding_point else "Not Provided"
        })

    # Sort classes alphabetically/numerically
    sorted_report_data = sorted(grouped_report_data.items())

    return render(request, 'management/tuition_fee_report.html', {
        'grouped_report_data': sorted_report_data,
        'grand_tuition_collected': grand_tuition_collected,
        'grand_tuition_pending': grand_tuition_pending,
        'billing_month_name': today.strftime('%B %Y'),
    })

@login_required
def manual_lookup(request):
    adm_no = request.GET.get('admission_no')

    student = Student.objects.filter(admission_no=adm_no).first()

    if student:

        return redirect('scan_student', qr_id=student.qr_code)
    else:
        messages.error(request, "Student not found with that Admission Number.")
        return redirect('scanner_page')

@login_required
def upload_students_excel(request):
    if request.method == "POST" and request.FILES.get('excel_file'):
        excel_file = request.FILES['excel_file']

        try:
            wb = openpyxl.load_workbook(excel_file, data_only=True)
            total_students_saved = 0

            for sheet_name in wb.sheetnames:
                sheet = wb[sheet_name]
                if sheet.max_row < 2:
                    continue

                # Strip spaces and convert row 1 headers to upper case cleanly
                row1_headers = [str(cell.value).strip().upper() if cell.value else "" for cell in sheet[1]]

                # --- NEW REVISED LAYOUT CHECK (lkga_nellikunn.xlsx / lkgD_nellikunn.xlsx) ---
                has_adm = any("ADMISSION" in h or "ADMN" in h for h in row1_headers)
                has_class = any("CLASS" in h for h in row1_headers)

                if has_class and has_adm:
                    adm_idx = next((i for i, h in enumerate(row1_headers) if "ADMISSION" in h or "ADMN" in h), None)
                    name_idx = next((i for i, h in enumerate(row1_headers) if "NAME" in h), None)
                    class_idx = next((i for i, h in enumerate(row1_headers) if "CLASS" in h), None)
                    doj_idx = next((i for i, h in enumerate(row1_headers) if "JOINING" in h or "DATE" in h), None)
                    tuition_idx = next((i for i, h in enumerate(row1_headers) if "TUITION" in h or "TOTAL FEE" in h), None)
                    bus_fee_idx = next((i for i, h in enumerate(row1_headers) if "BUS FEE" in h or "MONTHLY FEE" in h or "FEE / MONTH" in h), None)
                    boarding_idx = next((i for i, h in enumerate(row1_headers) if "BOARDING" in h or "STOP" in h), None)

                    for row in sheet.iter_rows(min_row=2, values_only=True):
                        if not row or adm_idx is None or row[adm_idx] is None:
                            continue

                        adm_no = str(row[adm_idx]).strip().split('.')[0]
                        if not adm_no or adm_no.lower() in ['none', 'null', '']:
                            continue

                        name = str(row[name_idx]).strip() if name_idx is not None and row[name_idx] else "Unknown"
                        resolved_class_name = str(row[class_idx]).strip().upper() if class_idx is not None and row[class_idx] else sheet_name
                        boarding_point = str(row[boarding_idx]).strip() if boarding_idx is not None and row[boarding_idx] else None

                        try: tuition_fee = int(float(row[tuition_idx] or 0))
                        except (ValueError, TypeError): tuition_fee = 0

                        try: monthly_bus_fee = int(float(row[bus_fee_idx] or 0))
                        except (ValueError, TypeError): monthly_bus_fee = 0

                        doj_raw = row[doj_idx] if doj_idx is not None else None
                        if isinstance(doj_raw, (datetime.date, datetime.datetime)):
                            date_of_joining = doj_raw.date() if isinstance(doj_raw, datetime.datetime) else doj_raw
                        else:
                            try: date_of_joining = datetime.datetime.strptime(str(doj_raw).split()[0], "%Y-%m-%d").date()
                            except: date_of_joining = timezone.now().date()

                        student_obj, _ = Student.objects.update_or_create(
                            admission_no=adm_no,
                            defaults={
                                'name': name,
                                'student_class': resolved_class_name,
                                'boarding_point': boarding_point,
                                'monthly_fee': monthly_bus_fee,
                                'tuition_fee': tuition_fee,
                                'date_of_joining': date_of_joining
                            }
                        )
                        total_students_saved += 1
                    continue # Successfully processed this layout, move to next sheet

                # --- LEGACY / FALLBACK FORMAT HANDLING (LKG (6).xlsx & older formats) ---
                sheet_sample_text = ""
                for r in range(1, min(sheet.max_row + 1, 4)):
                    sheet_sample_text += " " + " ".join([str(cell.value).lower() for cell in sheet[r] if cell.value])

                is_van_sheet = any(k in sheet_sample_text for k in ["van fee", "boarding point", "bus no", "fee / month"])

                resolved_class_name = sheet_name
                if "sheet" in sheet_name.lower():
                    banner_value = str(sheet.cell(row=2, column=1).value or "")
                    match = re.search(r'(LKG\s*[A-D])', banner_value, re.IGNORECASE)
                    if match:
                        resolved_class_name = match.group(1).upper()

                header_row_idx = 2 if sheet_name in ["Sheet2", "Sheet1"] and not is_van_sheet else 3
                if "ADMISSION NUMBER" not in [str(c.value).upper() for c in sheet[header_row_idx] if c.value] and not is_van_sheet:
                    if "ADMISSION NUMBER" in [str(c.value).upper() for c in sheet[2] if c.value]:
                        header_row_idx = 2

                headers = [str(cell.value).strip().upper() if cell.value else "" for cell in sheet[header_row_idx]]

                # --- TYPE A: VAN FEE SHEET (e.g., LKG (6).xlsx) ---
                if is_van_sheet:
                    adm_idx = next((i for i, h in enumerate(headers) if any(x in h for x in ["ADMN", "ADMISSION"])), None)
                    name_idx = next((i for i, h in enumerate(headers) if "NAME" in h), None)
                    stop_idx = next((i for i, h in enumerate(headers) if "BOARDING" in h), None)
                    fee_idx = next((i for i, h in enumerate(headers) if "FEE / MONTH" in h or "FEE/MONTH" in h), None)

                    raw_headers = [cell.value for cell in sheet[header_row_idx]]
                    month_cols = []
                    for i, h in enumerate(raw_headers):
                        if isinstance(h, (datetime.date, datetime.datetime)):
                            month_cols.append((i, h.date() if isinstance(h, datetime.datetime) else h))
                        elif h and re.match(r'^\d{4}-\d{2}-\d{2}', str(h).strip()):
                            parsed_date = datetime.datetime.strptime(str(h).strip().split()[0], "%Y-%m-%d").date()
                            month_cols.append((i, parsed_date))

                    for row in sheet.iter_rows(min_row=header_row_idx + 1, values_only=True):
                        if not row or adm_idx is None or row[adm_idx] is None:
                            continue

                        adm_no = str(row[adm_idx]).strip().split('.')[0]
                        if not adm_no or adm_no.lower() in ['none', 'null', '']:
                            continue

                        boarding_point = str(row[stop_idx]).strip() if stop_idx is not None and row[stop_idx] else None
                        try: monthly_bus_fee = int(float(row[fee_idx] or 0))
                        except ValueError: monthly_bus_fee = 0

                        raw_name = str(row[name_idx]).split('&')[0].strip() if name_idx is not None and row[name_idx] else "Unknown"

                        student_obj, _ = Student.objects.update_or_create(
                            admission_no=adm_no,
                            defaults={
                                'boarding_point': boarding_point,
                                'monthly_fee': monthly_bus_fee,
                            }
                        )
                        if not student_obj.name or student_obj.name == "Unknown":
                            student_obj.name = raw_name
                            student_obj.student_class = resolved_class_name
                            student_obj.save()

                        total_students_saved += 1

                        for col_idx, month_date in month_cols:
                            val = row[col_idx]
                            try: amount_paid = int(float(val or 0))
                            except ValueError: amount_paid = 0

                            if amount_paid > 0:
                                target_month = month_date.replace(day=1)
                                fee_rec, created = FeeRecord.objects.get_or_create(
                                    student=student_obj,
                                    month=target_month,
                                    defaults={
                                        'amount_paid': amount_paid,
                                        'payment_date': timezone.now().date(),
                                        'collected_by': request.user
                                    }
                                )
                                if not created:
                                    fee_rec.amount_paid = amount_paid
                                    fee_rec.save()

                # --- TYPE B: TUITION FEE SHEET (e.g., Old LKG (4).xlsx layout) ---
                else:
                    adm_idx = next((i for i, h in enumerate(headers) if "ADMISSION NUMBER" in h), None)
                    name_idx = next((i for i, h in enumerate(headers) if "NAME" in h), None)
                    doj_idx = next((i for i, h in enumerate(headers) if "JOINING" in h or "DATE" in h), None)
                    fee_idx = next((i for i, h in enumerate(headers) if "TOTAL FEE" in h), None)

                    if adm_idx is None or name_idx is None:
                        continue

                    for row in sheet.iter_rows(min_row=header_row_idx + 1, values_only=True):
                        if not row or row[adm_idx] is None:
                            continue

                        adm_no = str(row[adm_idx]).strip().split('.')[0]
                        if not adm_no or adm_no.lower() in ['none', 'null', '']:
                            continue

                        name = str(row[name_idx]).strip()
                        doj_raw = row[doj_idx] if doj_idx is not None else None
                        tuition_raw = row[fee_idx] if fee_idx is not None else 0

                        try: tuition_fee = int(float(tuition_raw or 0))
                        except ValueError: tuition_fee = 0

                        if isinstance(doj_raw, (datetime.date, datetime.datetime)):
                            date_of_joining = doj_raw.date() if isinstance(doj_raw, datetime.datetime) else doj_raw
                        else:
                            try: date_of_joining = datetime.datetime.strptime(str(doj_raw).split()[0], "%Y-%m-%d").date()
                            except: date_of_joining = timezone.now().date()

                        student_obj, _ = Student.objects.update_or_create(
                            admission_no=adm_no,
                            defaults={
                                'name': name,
                                'student_class': resolved_class_name,
                                'date_of_joining': date_of_joining,
                                'tuition_fee': tuition_fee
                            }
                        )
                        total_students_saved += 1

                        for idx, header_title in enumerate(headers):
                            if "TERM" in header_title and "TUITION" in header_title:
                                val = row[idx]
                                try: paid_amt = int(float(val or 0))
                                except (ValueError, TypeError): paid_amt = 0

                                if paid_amt > 0:
                                    fee_rec, created = FeeRecord.objects.get_or_create(
                                        student=student_obj,
                                        month=timezone.now().date().replace(day=1),
                                        defaults={
                                            'tuition_amount_paid': paid_amt,
                                            'payment_date': timezone.now().date(),
                                            'collected_by': request.user
                                        }
                                    )
                                    if not created:
                                        fee_rec.tuition_amount_paid = paid_amt
                                        fee_rec.save()

            messages.success(request, f"Successfully processed {total_students_saved} rows safely!")
            return redirect('manager_dashboard')

        except Exception as e:
            messages.error(request, f"Critical compilation failure: {e}")

    return render(request, 'management/upload_excel.html')

'''@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def upload_students_excel(request):
    if request.method == "POST" and request.FILES.get('excel_file'):
        excel_file = request.FILES['excel_file']

        try:
            wb = openpyxl.load_workbook(excel_file, data_only=True)
            sheet = wb.active


            headers = [str(cell.value).strip().lower() for cell in sheet[1]]


            field_mapping = {
                'admission_no': ['admission no', 'admission_no', 'adm no', 'admission number', 'id'],
                'name': ['name', 'student name', 'student_name'],
                'student_class': ['class', 'student class', 'student_class', 'grade'],
                'parent': ['parent', 'parent name', 'guardian', 'father name'],
                'address': ['address', 'location', 'residential address'],
                'phone':['phone','phone number','contact number','mobile'],
                'blood_group': ['blood group', 'blood_group', 'bg'],
                'bus': ['bus number', 'bus_no', 'bus', 'bus_number','boarding_point'],
                'monthly_fee': ['monthly fee', 'fee', 'monthly_fee', 'fees'],
                'tuition_fee':['tuition fee','admission fee','total tuition fee']
            }


            col_indices = {}
            for field, aliases in field_mapping.items():
                found_index = None
                for alias in aliases:
                    if alias in headers:
                        found_index = headers.index(alias)
                        break
                col_indices[field] = found_index


            if col_indices['name'] is None or col_indices['student_class'] is None:
                messages.error(request, "Failed: Could not find 'Name' or 'Class' columns in the uploaded file.")
                return redirect('upload_students_excel')

            # 4. Process data rows safely using the discovered indexes
            success_count = 0
            for row_idx, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):

                # Helper function to grab data safely even if the column doesn't exist in Excel
                def get_val(field_name, default=''):
                    idx = col_indices[field_name]
                    if idx is not None and idx < len(row) and row[idx] is not None:
                        return str(row[idx]).strip()
                    return default

                name = get_val('name')
                s_class = get_val('student_class')

                if not name or not s_class:  # Skip blank rows safely
                    continue


                adm_no = get_val('admission_no', default=f"TEMP-{row_idx}")
                parent = get_val('parent', default='Not Provided')
                address = get_val('address', default='Not Provided')
                bg = get_val('blood_group', default='')
                bus_num = get_val('bus', default=None)

                try:
                    fee = float(get_val('monthly_fee', default=0.00))
                except ValueError:
                    fee = 0.00


                bus_obj = None
                if bus_num:
                    bus_obj = Bus.objects.filter(bus_number=bus_num).first()


                Student.objects.update_or_create(
                    admission_no=adm_no,
                    defaults={
                        'name': name,
                        'student_class': s_class,
                        'parent': parent,
                        'address': address,
                        'blood_group': bg,
                        'bus': bus_obj,
                        'monthly_fee': fee,
                        'tuition_fee':tuition_fee,
                    }
                )
                success_count += 1

            messages.success(request, f"Successfully processed {success_count} students from Excel!")
            return redirect('manager_dashboard')

        except Exception as e:
            messages.error(request, f"Error processing file: {e}")

    return render(request, 'management/upload_excel.html')
'''
@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def link_qr_scanner(request):

    class_filter = get_manager_class_filter(request.user)
    if class_filter and 'deny_all' in class_filter:
        raise PermissionDenied

    user_groups = request.user.groups.values_list('name', flat=True)

    # 1. Handle Card Assignment Request (POST)
    if request.method == "POST":
        student_id = request.POST.get('student_id') or request.POST.get('selectedStudentId')
        qr_code_value = request.POST.get('qr_code', '').strip()

        if student_id and qr_code_value:
            try:
                # Fetch the targeted student profile

                student = get_object_or_404(Student, id=student_id)

                if not request.user.is_superuser:
                    is_student_nursery = student.student_class in NURSERY_CLASSES

                    if 'nursery_manager' in user_groups and not is_student_nursery:
                        messages.error(request, "Security Error: You are only permitted to link cards to Nursery Section students.")
                        return redirect('link_qr_scanner')

                    if 'higher_manager' in user_groups and is_student_nursery:
                        messages.error(request, "Security Error: You are only permitted to link cards to Higher Section students.")
                        return redirect('link_qr_scanner')

                # CRITICAL SELECTION: Check if ANY other student already claims this exact QR string
                existing_owner = Student.objects.filter(qr_code=qr_code_value).exclude(id=student.id).first()

                if existing_owner:
                    # BLOCK ASSIGNMENT: Raise a warning notice identifying the original owner
                    messages.error(
                        request,
                        f"Registration Denied: This QR card code is already linked to {existing_owner.name}."
                    )
                    return redirect('link_qr_scanner')

                # If the string is completely unique, update the record fields safely
                student.qr_code = qr_code_value
                student.save()

                messages.success(request, f"Successfully linked card token to {student.name}!")
                return redirect('link_qr_scanner')

            except Exception as e:
                messages.error(request, f"System Error: Could not verify assignment. {str(e)}")
                return redirect('link_qr_scanner')
        else:
            messages.error(request, "Invalid submission parameters. Please select a student card row.")
            return redirect('link_qr_scanner')

    # 2. Handle Directory Load (GET)

    students_query = Student.objects.all().order_by('student_class', 'name')

    if class_filter:
        if 'student_class__in' in class_filter:
            # Nursery Manager: Only list LKG to Class 4 students on the lookup grid
            students_query = students_query.filter(student_class__in=NURSERY_CLASSES)
        elif 'exclude_nursery' in class_filter:
            # Higher Section Manager: Only list Classes 5 to 7 on the lookup grid
            students_query = students_query.exclude(student_class__in=NURSERY_CLASSES)

    return render(request, 'management/link_qr_scanner.html', {'students': students_query})

@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def assign_card_to_student(request):
    if request.method == "POST":
        qr_id = request.POST.get('qr_id')
        student_id = request.POST.get('student_id')

        if not qr_id or not student_id:
            return JsonResponse({'status': 'error', 'message': 'Missing Card ID or Student ID.'})

        student = Student.objects.filter(id=student_id).first()

        if student:

            Student.objects.filter(qr_code=qr_id).update(qr_code=None)


            student.qr_code = qr_id
            student.save()

            return JsonResponse({'status': 'success', 'message': f"Card linked to {student.name}!"})

    return JsonResponse({'status': 'error', 'message': 'Invalid Request'})


@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def register_teacher(request):
    class_filter = get_manager_class_filter(request.user)
    if class_filter and 'deny_all' in class_filter:
        raise PermissionDenied

    user_groups = request.user.groups.values_list('name', flat=True)

    if request.method == "POST":
        username = request.POST.get('username','').strip()
        email = request.POST.get('email','').strip()
        password = request.POST.get('password')
        classroom_name = request.POST.get('classroom_name','').strip()

        # --- HIGH SECURITY BOUNDARY CHECK ---
        # Intercept and prevent cross-section tampering
        if not request.user.is_superuser and classroom_name:
            is_nursery_classroom = classroom_name in NURSERY_CLASSES
            if 'nursery_manager' in user_groups and not is_nursery_classroom:
                messages.error(request, "Security Error: You are only permitted to register nursery staff.")
                return redirect('manager_dashboard')
            if 'higher_manager' in user_groups and is_nursery_classroom:
                messages.error(request, "Security Error: You are only permitted to register higher section staff.")
                return redirect('manager_dashboard')

        if User.objects.filter(username=username).exists():
            messages.error(request, f"The username '{username}' is already taken. Please assign a unique ID or variation.")
            return redirect('register_teacher')

        # Create the staff credential
        new_teacher = User.objects.create_user(username=username, email=email, password=password)
        new_teacher.is_staff = True  # Grants access to log into standard checkout portals
        new_teacher.save()

        if classroom_name:
            # Look up if class exists, or generate a fresh database row automatically
            classroom, created = Classroom.objects.get_or_create(name=classroom_name)

            # Link this classroom to our newly created teacher user account profile instance
            classroom.teacher = new_teacher
            classroom.save()
            msg_suffix = f" and assigned to Classroom: {classroom_name}."
        else:
            msg_suffix = " (without classroom assignment)."

        messages.success(request, f"Successfully created credentials for {username}{msg_suffix}")
        return redirect('teacher_reports') # Corrected redirect name matching your system

    # 3. FIXED: Restrict vacant classrooms dropdown pool list based on active section context
    vacant_classrooms = Classroom.objects.filter(teacher__isnull=True)

    dropdown_classes = []

    if class_filter:
        if 'student_class__in' in class_filter:
            # Nursery Manager: pull existing database entries matching nursery list
            vacant_classrooms = vacant_classrooms.filter(name__in=NURSERY_CLASSES)
            dropdown_classes = [c.name for c in vacant_classrooms]

            # Fallback: if database table is fresh/empty, populate the nursery options manually
            if not dropdown_classes:
                dropdown_classes = NURSERY_CLASSES

        elif 'exclude_nursery' in class_filter:
            # Higher Section Manager: exclude any existing nursery classes from database
            vacant_classrooms = vacant_classrooms.exclude(name__in=NURSERY_CLASSES)
            dropdown_classes = [c.name for c in vacant_classrooms]

            # Fallback: if database does not contain higher classes rows yet, display them manually
            if not dropdown_classes:
                dropdown_classes = ['Class 5', 'Class 6', 'Class 7']
    else:
        # Superuser fallback view
        dropdown_classes = [c.name for c in vacant_classrooms]

    return render(request, 'management/register_teacher.html', {
        'classrooms': dropdown_classes,
    })

@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def teacher_monthly_reports(request):
    class_filter = get_manager_class_filter(request.user)
    if class_filter and 'deny_all' in class_filter:
        raise PermissionDenied

    now = timezone.now()

    # 1. Fetch all staff users (teachers)
    teachers = User.objects.filter(is_staff=True, is_superuser=False)

    # 2. Apply high-security data isolation rules directly to the teachers query
    if class_filter:
        if 'student_class__in' in class_filter:
            # Nursery Manager: Only get teachers assigned to a Classroom name in NURSERY_CLASSES
            teachers = teachers.filter(assigned_class__name__in=NURSERY_CLASSES)
        elif 'exclude_nursery' in class_filter:
            # Higher Section Manager: Exclude teachers assigned to nursery classrooms
            teachers = teachers.exclude(assigned_class__name__in=NURSERY_CLASSES)

    report_data = []

    # 3. Compile the filtered report data
    for teacher in teachers:
        # Get their assigned classroom details safely
        assigned_class = getattr(teacher, 'assigned_class', None)
        class_name = assigned_class.name if assigned_class else "No Class Assigned"

        # Calculate fees collected by this specific teacher THIS MONTH
        # (Using your 'collections' related_name query tracker)
        monthly_collection = teacher.collections.filter(
            updated_at__year=now.year,
            updated_at__month=now.month
        ).aggregate(total=Sum('amount_paid'))['total'] or 0.00

        report_data.append({
            'teacher_name': teacher.get_full_name() or teacher.username,
            'class_name': class_name,
            'collection_this_month': monthly_collection
        })

    return render(request, 'management/teacher_reports.html', {
        'reports': report_data,
        'current_month': now.strftime('%B %Y')
    })

@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def edit_student_profile(request, admission_no):
    user_groups = request.user.groups.values_list('name', flat=True)

    # 1. Standardize and clean the token just like the scanner inputs
    clean_search_token = str(admission_no).strip()

    # 2. Match the identical working query pattern from your staff view
    student = (
        Student.objects.filter(qr_code=clean_search_token).first() or
        Student.objects.filter(admission_no=clean_search_token).first()
    )
    # 2. If the student doesn't exist anywhere in the school, show a 404
    if not student:
        raise Http404(f"No student record exists in the system for identifier: '{qr_id}'")

    # 3. FIXED: Clear, descriptive security validation checks
    if not request.user.is_superuser:
        # Standardize the class string to avoid layout/space bugs
        current_student_class = str(student.student_class).strip()
        is_student_nursery = current_student_class in NURSERY_CLASSES

        if 'nursery_manager' in user_groups and not is_student_nursery:
            messages.error(request, f"Access Denied: '{student.name}' belongs to {current_student_class}. You are only permitted to edit Nursery/Primary classes.")
            return redirect('manager_dashboard')

        if 'higher_manager' in user_groups and is_student_nursery:
            messages.error(request, f"Access Denied: '{student.name}' belongs to {current_student_class}. You are only permitted to edit Higher Secondary classes.")
            return redirect('manager_dashboard')

    # 4. Process form submissions safely
    if request.method == 'POST':
        form = StudentForm(request.POST, instance=student)


        if form.is_valid():
            form.save()
            messages.success(request, f"Profile for {student.name} updated successfully!")
            return redirect('manager_dashboard')
    else:
        form = StudentForm(instance=student)

        if 'admission_no' in form.fields:
            form.fields['admission_no'].widget.attrs['readonly'] = True
            form.fields['admission_no'].widget.attrs['style'] = 'background-color: #f1f5f9; cursor: not-allowed;'

    return render(request, 'management/edit_student.html', {
        'form': form,
        'student': student
    })


@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def pending_dues_report(request):
    user_groups = request.user.groups.values_list('name', flat=True)
    is_nursery = 'nursery_manager' in user_groups
    is_higher = 'higher_manager' in user_groups

    students_base = Student.objects.prefetch_related('fees')

    if request.user.is_superuser:
        # Superuser sees everything
        students_base = students_base.all()
        section_title = "Global Institution Ledger"
    elif is_nursery:
        # Strict isolation: filter only Nursery/Lower primary records (LKG to Class 4)
        students_base = students_base.filter(student_class__in=NURSERY_CLASSES)
        section_title = "Nursery & Primary Section Ledger (Upto Class 4)"
    elif is_higher:
        # Strict isolation: exclude Nursery records entirely (Class 5+)
        students_base = students_base.exclude(student_class__in=NURSERY_CLASSES)
        section_title = "Higher Section Administrative Ledger (Class 5+)"
    else:
        raise PermissionDenied

    today = timezone.now().date()

    # Academic Window Alignment (June to March)
    if today.month in [1, 2, 3]:
        academic_start_year = today.year - 1
    else:
        academic_start_year = today.year

    session_start = datetime.date(academic_start_year, 6, 1)
    session_end = datetime.date(academic_start_year + 1, 3, 31)

    # Fetch all students for evaluating both categories
    all_students = students_base.order_by('student_class', 'name')

    bus_pending_list = []
    tuition_pending_list = []

    grand_bus_pending = 0
    grand_tuition_pending = 0

    for s in students_base:
        # Pull payments restricted specifically to the active academic session
        student_session_records = s.fees.filter(month__gte=session_start, month__lte=session_end)

        base_bus_fee = int(getattr(s, 'monthly_fee', 0) or 0)
        if base_bus_fee > 0:
            total_bus_paid_pool = int(student_session_records.aggregate(Sum('amount_paid'))['amount_paid__sum'] or 0)

            # Replicate chronological check for accurate rolling deficits
            current_date_pointer = session_start
            end_date_pointer = min(today.replace(day=1), session_end)
            total_bus_due = 0

            while current_date_pointer <= end_date_pointer:
                if total_bus_paid_pool >= base_bus_fee:
                    total_bus_paid_pool -= base_bus_fee
                else:
                    total_bus_due += (base_bus_fee - total_bus_paid_pool)
                    total_bus_paid_pool = 0

                if current_date_pointer.month == 12:
                    current_date_pointer = datetime.date(current_date_pointer.year + 1, 1, 1)
                else:
                    current_date_pointer = datetime.date(current_date_pointer.year, current_date_pointer.month + 1, 1)

            if total_bus_due > 0:
                bus_pending_list.append({
                    'student': s,
                    'pending_amount': total_bus_due,
                    'boarding_point': s.boarding_point if s.boarding_point else "Not Provided"
                })
                grand_bus_pending += total_bus_due

        # 2. --- TUITION FEE PENDING CALCULATION (For ALL students) ---
        base_tuition_fee = int(getattr(s, 'tuition_fee', 0) or 0)
        total_tuition_paid_pool = int(student_session_records.aggregate(Sum('tuition_amount_paid'))['tuition_amount_paid__sum'] or 0)

        current_date_pointer = session_start
        end_date_pointer = min(today.replace(day=1), session_end)
        total_tuition_due = 0

        while current_date_pointer <= end_date_pointer:
            if total_tuition_paid_pool >= base_tuition_fee:
                total_tuition_paid_pool -= base_tuition_fee
            else:
                total_tuition_due += (base_tuition_fee - total_tuition_paid_pool)
                total_tuition_paid_pool = 0

            if current_date_pointer.month == 12:
                current_date_pointer = datetime.date(current_date_pointer.year + 1, 1, 1)
            else:
                current_date_pointer = datetime.date(current_date_pointer.year, current_date_pointer.month + 1, 1)

        if total_tuition_due > 0:
            tuition_pending_list.append({
                'student': s,
                'pending_amount': total_tuition_due,
                'boarding_point': s.boarding_point if s.boarding_point else "Not Provided"
            })
            grand_tuition_pending += total_tuition_due

    context = {
        'bus_pending_students': bus_pending_list,
        'grand_bus_pending': grand_bus_pending,
        'tuition_pending_students': tuition_pending_list,
        'grand_tuition_pending': grand_tuition_pending,
        'grand_combined_pending': grand_bus_pending + grand_tuition_pending,
        'billing_month_name': today.strftime('%B %Y'),
        'section_title': section_title,
    }
    return render(request, 'management/pending_dues_report.html', context)

@login_required
@allowed_managers(allowed_groups=['nursery_manager', 'higher_manager'])
def manager_create_student(request):
    user_groups = request.user.groups.values_list('name', flat=True)
    #buses = Bus.objects.all()
    buses = Bus.objects.all().order_by('bus_number')


    if 'nursery_manager' in user_groups:
        permitted_classes = NURSERY_CLASSES
    elif 'higher_manager' in user_groups:
        # AUTOMATIC: Extract all classes from the database that are NOT in nursery
        all_db_classes = Student.objects.values_list('student_class', flat=True).distinct()
        permitted_classes = [c for c in all_db_classes if c and c not in NURSERY_CLASSES]

        # Fallback: If it's a completely fresh database with no students added yet
        if not permitted_classes:
            permitted_classes = ['Class 5', 'Class 6', 'Class 7']
    else:
        # Superusers see everything
        all_db_classes = Student.objects.values_list('student_class', flat=True).distinct()
        higher_classes = [c for c in all_db_classes if c and c not in NURSERY_CLASSES]
        permitted_classes = NURSERY_CLASSES + (higher_classes if higher_classes else ['Class 5', 'Class 6', 'Class 7'])

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        admission_no = request.POST.get('admission_no', '').strip()
        student_class = request.POST.get('student_class', '').strip()
        parent = request.POST.get('parent', '').strip()
        address = request.POST.get('address', '').strip()
        phone = request.POST.get('phone', '').strip() or None
        photo = request.POST.get('photo', '').strip() or None
        blood_group = request.POST.get('blood_group', '').strip()
        monthly_fee = request.POST.get('monthly_fee', '0.00')
        tuition_fee = request.POST.get('tuition_fee', '9500').strip() or '9500'
        boarding_point = request.POST.get('boarding_point', '').strip()
        bus_route = request.POST.get('bus', '').strip()
        qr_code = request.POST.get('qr_code', '').strip() or None

        if not request.user.is_superuser:
            if not student_class or student_class not in permitted_classes:
                messages.error(request, "❌ Security Error: Invalid class selection for your authorization group.")
                return render(request, 'management/add_student_form.html', {
                    'buses': buses,
                    'classrooms_list': permitted_classes
                })

        # Validation 1: Guarantee Unique Admission Number
        if Student.objects.filter(admission_no=admission_no).exists():
            messages.error(request, f"❌ Registration failed: Admission No '{admission_no}' already exists in the system.")
            return render(request, 'management/add_student_form.html', {'buses': buses})

        # Validation 2: Guarantee Unique QR code if one was provided
        if qr_code and Student.objects.filter(qr_code=qr_code).exists():
            messages.error(request, f"❌ Registration failed: QR Code identity allocation sequence is already linked to another student.")
            return render(request, 'management/add_student_form.html', {'buses': buses})


        # Build database student entry
        try:
            Student.objects.create(
                name=name,
                admission_no=admission_no,
                student_class=student_class,
                parent=parent,
                address=address,
                phone=phone,
                photo=photo,
                blood_group=blood_group,
                monthly_fee=monthly_fee,
                tuition_fee=tuition_fee,
                boarding_point=boarding_point,
                qr_code=qr_code
            )
            messages.success(request, f"🎉 Student '{name}' onboarded into system registry successfully!")
            return redirect('add_new_student') # Reloads form clean on success
        except Exception as e:
            messages.error(request, f"❌ System processing error: {str(e)}")

    return render(request, 'management/add_student_form.html', {'buses': buses, 'classrooms_list':permitted_classes})