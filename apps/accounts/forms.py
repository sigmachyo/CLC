from django import forms
from django.core.validators import RegexValidator
from django.contrib.auth.password_validation import validate_password

class EmailForm(forms.Form):
    email=forms.EmailField(label="Электронная почта",max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete":"email"}))

class CodeForm(forms.Form):
    code=forms.CharField(label="Код из письма",min_length=6,max_length=6,strip=True,
        validators=[RegexValidator(r"^[0-9]{6}$","Введите шесть цифр.")],
        widget=forms.TextInput(attrs={"inputmode":"numeric","autocomplete":"one-time-code"}))

class SetPasswordForm(forms.Form):
    password=forms.CharField(label="Пароль",min_length=15,max_length=128,strip=False,
        help_text="Не менее 15 символов.",
        widget=forms.PasswordInput(attrs={"autocomplete":"new-password"}))
    repeat=forms.CharField(label="Повторите пароль",min_length=15,max_length=128,strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete":"new-password"}))
    def clean(self):
        data=super().clean()
        password=data.get("password")
        if password and data.get("repeat")!=password:
            self.add_error("repeat","Пароли не совпадают.")
        if password:
            try: validate_password(password)
            except forms.ValidationError as e: self.add_error("password",e)
        return data

class LoginForm(EmailForm):
    password=forms.CharField(label="Пароль",max_length=128,strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete":"current-password"}))

class ProfileForm(forms.Form):
    first_name=forms.CharField(label="Имя",required=False,max_length=100,
        widget=forms.TextInput(attrs={"autocomplete":"given-name"}))
    last_name=forms.CharField(label="Фамилия",required=False,max_length=100,
        widget=forms.TextInput(attrs={"autocomplete":"family-name"}))
    phone=forms.CharField(label="Телефон",required=False,max_length=32,
        validators=[RegexValidator(r"^\+[1-9][0-9]{7,14}$","Используйте формат +7… без пробелов.")],
        widget=forms.TextInput(attrs={"autocomplete":"tel","inputmode":"tel"}))

class ConfirmPasswordForm(forms.Form):
    password=forms.CharField(label="Текущий пароль",max_length=128,strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete":"current-password"}))

class DeleteForm(ConfirmPasswordForm):
    confirm=forms.BooleanField(label="Подтверждаю удаление аккаунта и его личных данных")


class ResetForm(CodeForm, SetPasswordForm):
    code = forms.CharField(label="Код из письма", validators=[RegexValidator(r"^[0-9]{6}$")],
                           max_length=6, widget=forms.PasswordInput(attrs={
                               "inputmode": "numeric", "autocomplete": "one-time-code"}))
