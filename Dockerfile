FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py admin_features.py dependency_manager.py project_workflows.py ui_text.py ui_cards.py .
CMD ["python", "bot.py"]
