let checkoutScriptPromise

export function ensureRazorpayCheckout() {
  if (window.Razorpay) return Promise.resolve()
  if (checkoutScriptPromise) return checkoutScriptPromise

  checkoutScriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://checkout.razorpay.com/v1/checkout.js'
    script.async = true
    script.dataset.razorpayCheckout = 'true'
    script.onload = resolve
    script.onerror = () => {
      checkoutScriptPromise = null
      script.remove()
      reject(new Error('Secure checkout could not load. Check your connection and try again.'))
    }
    document.body.appendChild(script)
  })

  return checkoutScriptPromise
}

export function downloadBillingReceipt(blob, name) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  URL.revokeObjectURL(url)
}

