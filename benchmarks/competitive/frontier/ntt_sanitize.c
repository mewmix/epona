#include <assert.h>
#include "ntt_control.c"
int main(void) {
    for (unsigned n = 1; n <= 32768; n *= 2) {
        uint8_t *a = malloc(n);
        uint32_t *out = calloc(2*n, sizeof(*out));
        for (unsigned i=0; i<n; ++i) a[i] = 127;
        assert(product(a,a,n,out,1)==0);
        for (unsigned i=1; i<=2*n; ++i)
            assert(out[i-1]==127*127*(i<=n ? i : 2*n-i));
        a[0]=128;
        assert(product(a,a,n,out,1)==-1);
        free(a); free(out);
    }
    return 0;
}
