from django import forms
from .models import Student, FeeRecord, Bus

class StudentForm(forms.ModelForm):

    class Meta:
        model = Student

        fields = ['admission_no', 'name', 'student_class', 'parent', 'address', 'phone','blood_group', 'monthly_fee','tuition_fee','boarding_point']
        widgets = {
            'address': forms.Textarea(attrs={'rows': 3}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'admission_no': forms.TextInput(attrs={'class': 'form-control'}),
            'boarding_point': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter boarding point (Optional)'
            }),
            'date_of_joining': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control'
            }),
        }

class FeePaymentForm(forms.ModelForm):
    class Meta:
        model = FeeRecord
        fields = ['student', 'month', 'amount_paid', 'tuition_amount_paid',  'payment_date']
        widgets = {

            'payment_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
            }),
        }