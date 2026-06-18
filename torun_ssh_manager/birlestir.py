import os

# Sadece bu uzantılara sahip kod dosyalarını alacağız (veritabanı veya exe'leri almayacağız)
uzantilar = ('.py', '.html', '.bat', '.ini')
# İçine girmeyeceğimiz klasörler
yok_sayilacaklar = ('venv', '.git', '__pycache__', 'birlestir.py')

with open('tum_proje_kodlari.txt', 'w', encoding='utf-8') as cikti:
    for root, dirs, files in os.walk('.'):
        # Gereksiz klasörleri atla
        dirs[:] = [d for d in dirs if d not in yok_sayilacaklar]
        
        for dosya in files:
            if dosya.endswith(uzantilar) and dosya not in yok_sayilacaklar:
                dosya_yolu = os.path.join(root, dosya)
                
                # Dosya isimlerini belirgin bir sekilde ayir
                cikti.write(f"\n{'='*70}\n")
                cikti.write(f"DOSYA: {dosya_yolu}\n")
                cikti.write(f"{'='*70}\n\n")
                
                try:
                    with open(dosya_yolu, 'r', encoding='utf-8') as f:
                        cikti.write(f.read() + "\n")
                except Exception as e:
                    cikti.write(f"[Okuma Hatasi: {e}]\n")

print("Islem tamam! Tum kodlar 'tum_proje_kodlari.txt' dosyasinda birlestirildi.")