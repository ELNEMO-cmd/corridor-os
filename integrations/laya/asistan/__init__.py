"""Yerel asistanın model ve alt süreçleri yalnız CPU kullanır."""
import os

os.environ["CUDA_VISIBLE_DEVICES"] = ""
