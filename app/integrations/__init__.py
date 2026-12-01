"""Integraciones con proveedores externos: HProxy y NOWPayments.

Cada integración expone un Protocol; hay implementación Mock (desarrollo y
pruebas) y cliente HTTP real (httpx). Nada se marca como "funcional en
producción" sin haber sido probado contra la API real.
"""
