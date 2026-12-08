import axios from 'axios'
import { getToken } from './auth'

function authHeaders() {
  const token = getToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

export async function getPlans() {
  const res = await axios.get('/api/payment/plans', { timeout: 15000 })
  return res.data.data
}

export async function createCheckoutSession(planType = 'monthly') {
  const res = await axios.post(
    '/api/payment/create-checkout',
    { plan_type: planType },
    { headers: authHeaders(), timeout: 30000 }
  )
  return res.data.data
}

export async function getOrders() {
  const res = await axios.get('/api/payment/orders', { headers: authHeaders(), timeout: 30000 })
  return res.data.data
}
