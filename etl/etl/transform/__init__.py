"""กฎและการแปลงข้อมูลระดับแถว/batch ของชั้น raw -> stg (ไม่แตะ database)

quality.py     ฉบับอ้างอิง ทำทีละแถว
transforms.py  ฉบับที่รันจริง ทำทั้ง batch ด้วย pandas
pipeline.py    โครง step
parity.py      เทียบสองฉบับ (make parity)
"""
