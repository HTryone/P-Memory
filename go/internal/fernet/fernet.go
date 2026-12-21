package fernet

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"strings"
	"time"
)

var (
	ErrInvalidToken = errors.New("invalid fernet token")
	ErrInvalidKey   = errors.New("invalid fernet key")
)

type Key struct {
	signing    []byte
	encryption []byte
	raw        []byte
}

func GenerateKey() ([]byte, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return nil, err
	}
	encoded := make([]byte, base64.URLEncoding.EncodedLen(len(raw)))
	base64.URLEncoding.Encode(encoded, raw)
	return encoded, nil
}

func ParseKey(encoded []byte) (*Key, error) {
	text := strings.TrimSpace(string(encoded))
	raw, err := base64.URLEncoding.DecodeString(text)
	if err != nil {
		raw, err = base64.RawURLEncoding.DecodeString(text)
	}
	if err != nil || len(raw) != 32 {
		return nil, ErrInvalidKey
	}
	return &Key{
		signing:    append([]byte{}, raw[:16]...),
		encryption: append([]byte{}, raw[16:]...),
		raw:        append([]byte{}, raw...),
	}, nil
}

func (key *Key) Encrypt(plaintext []byte) ([]byte, error) {
	block, err := aes.NewCipher(key.encryption)
	if err != nil {
		return nil, err
	}
	padding := aes.BlockSize - len(plaintext)%aes.BlockSize
	padded := make([]byte, len(plaintext)+padding)
	copy(padded, plaintext)
	for index := len(plaintext); index < len(padded); index++ {
		padded[index] = byte(padding)
	}
	iv := make([]byte, aes.BlockSize)
	if _, err := rand.Read(iv); err != nil {
		return nil, err
	}
	ciphertext := make([]byte, len(padded))
	cipher.NewCBCEncrypter(block, iv).CryptBlocks(ciphertext, padded)

	token := make([]byte, 0, 1+8+aes.BlockSize+len(ciphertext)+sha256.Size)
	token = append(token, 0x80)
	timestamp := make([]byte, 8)
	binary.BigEndian.PutUint64(timestamp, uint64(time.Now().Unix()))
	token = append(token, timestamp...)
	token = append(token, iv...)
	token = append(token, ciphertext...)
	mac := hmac.New(sha256.New, key.signing)
	_, _ = mac.Write(token)
	token = append(token, mac.Sum(nil)...)

	encoded := make([]byte, base64.URLEncoding.EncodedLen(len(token)))
	base64.URLEncoding.Encode(encoded, token)
	return encoded, nil
}

func (key *Key) Decrypt(encoded []byte) ([]byte, error) {
	rawToken, err := base64.URLEncoding.DecodeString(strings.TrimSpace(string(encoded)))
	if err != nil {
		rawToken, err = base64.RawURLEncoding.DecodeString(strings.TrimSpace(string(encoded)))
	}
	if err != nil {
		return nil, ErrInvalidToken
	}
	minimum := 1 + 8 + aes.BlockSize + aes.BlockSize + sha256.Size
	if len(rawToken) < minimum || rawToken[0] != 0x80 {
		return nil, ErrInvalidToken
	}
	payload := rawToken[:len(rawToken)-sha256.Size]
	providedMAC := rawToken[len(rawToken)-sha256.Size:]
	mac := hmac.New(sha256.New, key.signing)
	_, _ = mac.Write(payload)
	expectedMAC := mac.Sum(nil)
	if subtle.ConstantTimeCompare(providedMAC, expectedMAC) != 1 {
		return nil, ErrInvalidToken
	}
	iv := payload[9:25]
	ciphertext := payload[25:]
	if len(ciphertext) == 0 || len(ciphertext)%aes.BlockSize != 0 {
		return nil, ErrInvalidToken
	}
	block, err := aes.NewCipher(key.encryption)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrInvalidToken, err)
	}
	plaintext := make([]byte, len(ciphertext))
	cipher.NewCBCDecrypter(block, iv).CryptBlocks(plaintext, ciphertext)
	padding := int(plaintext[len(plaintext)-1])
	if padding < 1 || padding > aes.BlockSize || padding > len(plaintext) {
		return nil, ErrInvalidToken
	}
	for _, value := range plaintext[len(plaintext)-padding:] {
		if int(value) != padding {
			return nil, ErrInvalidToken
		}
	}
	return plaintext[:len(plaintext)-padding], nil
}
