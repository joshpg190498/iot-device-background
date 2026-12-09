// fedsbc-enroll: gets this device's own certificate from the server (fleet provisioning).
//
// The device creates its private key here (it never leaves the device), builds a CSR
// and sends it to the artifact gateway, authenticated with the shared claim
// certificate. The server answers with a certificate for this device ID only.
//
//	fedsbc-enroll -server https://192.168.1.41:8443 -id NODE001 -certs /opt/fedsbc/certs
//
// Files in -certs:
//
//	in:  ca-crt.pem (platform CA), claim-crt.pem, claim-key.pem (shared claim certificate)
//	out: client-crt.pem (device certificate + issuing CA), client-key.pem
//
// If a valid certificate for this ID already exists, nothing is done (use -force to
// enroll again; the server must have the enrollment open for this device).
package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const renewBefore = 30 * 24 * time.Hour

func main() {
	server := flag.String("server", "", "artifact gateway base URL, for example https://192.168.1.41:8443")
	id := flag.String("id", "", "device ID (must be registered on the server)")
	certs := flag.String("certs", "/opt/fedsbc/certs", "certificates folder")
	force := flag.Bool("force", false, "enroll again even if a valid certificate exists")
	flag.Parse()
	if *server == "" || *id == "" {
		fail("faltan -server y/o -id")
	}
	if err := run(strings.TrimRight(*server, "/"), *id, *certs, *force); err != nil {
		fail(err.Error())
	}
}

func fail(msg string) {
	fmt.Fprintf(os.Stderr, "fedsbc-enroll: ERROR: %s\n", msg)
	os.Exit(1)
}

func run(server, id, dir string, force bool) error {
	caPEM, err := os.ReadFile(filepath.Join(dir, "ca-crt.pem"))
	if err != nil {
		return fmt.Errorf("falta la CA de la plataforma: %w", err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(caPEM) {
		return errors.New("ca-crt.pem inválido")
	}

	if !force {
		if ok, why := currentValid(dir, id, roots); ok {
			fmt.Printf("fedsbc-enroll: %s ya tiene certificado propio (%s); no se hace nada\n", id, why)
			return nil
		}
	}

	claim, err := tls.LoadX509KeyPair(filepath.Join(dir, "claim-crt.pem"), filepath.Join(dir, "claim-key.pem"))
	if err != nil {
		return fmt.Errorf("falta el certificado de inscripción (claim-crt.pem, claim-key.pem): %w", err)
	}

	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return err
	}
	csrDER, err := x509.CreateCertificateRequest(rand.Reader,
		&x509.CertificateRequest{Subject: pkix.Name{CommonName: id}}, key)
	if err != nil {
		return err
	}
	body, _ := json.Marshal(map[string]string{
		"device_id": id,
		"csr":       string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE REQUEST", Bytes: csrDER})),
	})

	client := &http.Client{Timeout: 30 * time.Second, Transport: &http.Transport{
		TLSClientConfig: &tls.Config{Certificates: []tls.Certificate{claim}, RootCAs: roots, MinVersion: tls.VersionTLS12},
	}}
	resp, err := client.Post(server+"/v1/enroll", "application/json", bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("no se pudo contactar a la pasarela %s: %w", server, err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	switch resp.StatusCode {
	case http.StatusOK:
	case http.StatusConflict:
		return fmt.Errorf("el servidor tiene la inscripción de %s cerrada (ya fue inscrito).\n"+
			"  Para reinstalar, abrirla en el servidor:\n"+
			"  UPDATE DEVICES SET ENROLLMENT_OPEN = TRUE WHERE ID_DEVICE = '%s';", id, id)
	case http.StatusForbidden:
		return fmt.Errorf("el servidor rechazó la inscripción de %s: %s\n"+
			"  ¿Está registrado el ID en la tabla DEVICES?", id, strings.TrimSpace(string(raw)))
	default:
		return fmt.Errorf("la pasarela respondió HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(raw)))
	}

	var out struct {
		Certificate string `json:"certificate"`
		NotAfter    string `json:"not_after"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return fmt.Errorf("respuesta inválida: %w", err)
	}
	// Check what we got before writing anything: our key, our ID, trusted chain.
	leaf, inter, err := parseChain([]byte(out.Certificate))
	if err != nil {
		return err
	}
	if !leaf.PublicKey.(*ecdsa.PublicKey).Equal(&key.PublicKey) {
		return errors.New("el certificado recibido no corresponde a la clave generada")
	}
	if leaf.Subject.CommonName != id {
		return fmt.Errorf("el certificado recibido es para %q, no para %q", leaf.Subject.CommonName, id)
	}
	if _, err := leaf.Verify(x509.VerifyOptions{Roots: roots, Intermediates: inter,
		KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}}); err != nil {
		return fmt.Errorf("el certificado recibido no es de la CA de la plataforma: %w", err)
	}

	keyDER, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return err
	}
	if err := writeAtomic(filepath.Join(dir, "client-key.pem"),
		pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER}), 0o640); err != nil {
		return err
	}
	if err := writeAtomic(filepath.Join(dir, "client-crt.pem"), []byte(out.Certificate), 0o644); err != nil {
		return err
	}
	fmt.Printf("fedsbc-enroll: %s inscrito; certificado propio válido hasta %s\n", id, leaf.NotAfter.Format("2006-01-02"))
	return nil
}

// currentValid: client-crt.pem exists, is for this ID, chains to the CA and is not
// close to expiry.
func currentValid(dir, id string, roots *x509.CertPool) (bool, string) {
	data, err := os.ReadFile(filepath.Join(dir, "client-crt.pem"))
	if err != nil {
		return false, ""
	}
	if _, err := tls.LoadX509KeyPair(filepath.Join(dir, "client-crt.pem"), filepath.Join(dir, "client-key.pem")); err != nil {
		return false, ""
	}
	leaf, inter, err := parseChain(data)
	if err != nil || leaf.Subject.CommonName != id || time.Until(leaf.NotAfter) < renewBefore {
		return false, ""
	}
	if _, err := leaf.Verify(x509.VerifyOptions{Roots: roots, Intermediates: inter,
		KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}}); err != nil {
		return false, ""
	}
	return true, "vence " + leaf.NotAfter.Format("2006-01-02")
}

func parseChain(data []byte) (*x509.Certificate, *x509.CertPool, error) {
	var certs []*x509.Certificate
	for {
		var block *pem.Block
		block, data = pem.Decode(data)
		if block == nil {
			break
		}
		c, err := x509.ParseCertificate(block.Bytes)
		if err != nil {
			return nil, nil, err
		}
		certs = append(certs, c)
	}
	if len(certs) == 0 {
		return nil, nil, errors.New("no se recibió ningún certificado")
	}
	inter := x509.NewCertPool()
	for _, c := range certs[1:] {
		inter.AddCert(c)
	}
	return certs[0], inter, nil
}

// writeAtomic writes to a temp file and renames, so a cut never leaves half a file.
func writeAtomic(path string, data []byte, mode os.FileMode) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, mode); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}
