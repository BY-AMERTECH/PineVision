// Set this to the deployed backend origin before publishing the frontend to Vercel.
// Leave empty for local Flask development.
window.PINEVISION_API_BASE =
  window.PINEVISION_API_BASE ||
  (['localhost', '127.0.0.1'].includes(window.location.hostname)
    ? (window.location.port === '5000' ? '' : 'http://127.0.0.1:5000')
    : "https://pinevision-backend.whiteisland-36ad8831.eastasia.azurecontainerapps.io");
