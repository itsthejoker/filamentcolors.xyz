echo "Restarting app..."
sudo service gunicorn restart && sudo service qcluster restart && sudo service nginx restart
