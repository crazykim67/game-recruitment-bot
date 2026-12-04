"""Create the encryption key locally; never run this in public Actions logs."""
from cryptography.fernet import Fernet

if __name__ == "__main__":
    print("아래 값을 GitHub Secret STATE_ENCRYPTION_KEY에 저장하고 안전하게 별도 보관하세요.")
    print("공개 채팅·커밋·스크린샷에 노출하지 마세요. 기존 키를 바꾸면 상태 복구가 안 됩니다.")
    print(Fernet.generate_key().decode("ascii"))
