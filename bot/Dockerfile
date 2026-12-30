FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY stars_bot.py ./stars_bot.py
CMD ["python", "stars_bot.py"]
